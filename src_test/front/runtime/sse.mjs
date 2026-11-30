/** Complete UTF-8 SSE frames only; application cursors advance after receipt. */
export class FeedError extends Error {
  constructor(code, retryable = false) { super(code); this.name = "FeedError"; this.code = code; this.retryable = retryable; }
}

export class SSEDecoder {
  constructor({ maxFrameChars = 100000, maxStreamBytes = 2000000 } = {}) {
    this.decoder = new TextDecoder("utf-8", { fatal: true });
    this.buffer = ""; this.data = []; this.event = ""; this.lastId = null; this.explicitId = false;
    this.frameChars = 0; this.streamBytes = 0;
    this.maxFrameChars = maxFrameChars; this.maxStreamBytes = maxStreamBytes;
  }
  line(line) {
    if (line === "") {
      const frame = this.data.length ? { event: this.event || "message", data: this.data.join("\n"), id: this.lastId, explicitId: this.explicitId } : null;
      this.data = []; this.event = ""; this.explicitId = false; this.frameChars = 0;
      return frame;
    }
    if (line.startsWith(":")) return null;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "data") this.data.push(value);
    else if (field === "event") this.event = value;
    else if (field === "id" && !value.includes("\0")) { this.lastId = value; this.explicitId = true; }
    return null;
  }
  push(chunk, final = false) {
    this.streamBytes += chunk.byteLength;
    if (this.streamBytes > this.maxStreamBytes) throw new FeedError("feed_stream_limit");
    try { this.buffer += this.decoder.decode(chunk, { stream: !final }); }
    catch { throw new FeedError("feed_utf8_incomplete_or_invalid", true); }
    const frames = [];
    while (true) {
      const end = this.buffer.search(/[\r\n]/);
      if (end < 0) break;
      if (this.buffer[end] === "\r" && end + 1 === this.buffer.length && !final) break;
      const consumed = this.buffer.slice(end, end + 2) === "\r\n" ? end + 2 : end + 1;
      const line = this.buffer.slice(0, end);
      this.buffer = this.buffer.slice(consumed);
      this.frameChars += line.length + 1;
      if (this.frameChars > this.maxFrameChars) throw new FeedError("feed_frame_limit");
      const frame = this.line(line);
      if (frame) frames.push(frame);
    }
    if (this.frameChars + this.buffer.length > this.maxFrameChars) throw new FeedError("feed_frame_limit");
    return frames;
  }
}

export function recordId(value) {
  if (typeof value !== "string" || !value.length || value.length > 128 || value.trim() !== value || /[\u0000-\u001f\u007f]/.test(value))
    throw new FeedError("feed_protocol_invalid");
  return value;
}

export function exactKeys(value, keys) {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).sort().join("|") === [...keys].sort().join("|");
}

export function canonical(value) {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value !== null && typeof value === "object")
    return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
  return JSON.stringify(value);
}

export async function fingerprint(value) {
  if (!globalThis.crypto?.subtle) throw new FeedError("feed_crypto_unavailable");
  const bytes = new TextEncoder().encode(canonical(value));
  const hash = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map(byte => byte.toString(16).padStart(2, "0")).join("");
}
