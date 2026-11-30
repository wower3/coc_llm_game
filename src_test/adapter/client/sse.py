"""Incremental UTF-8 SSE framing. Only blank-line-terminated events are emitted."""

import codecs
from dataclasses import dataclass


class ClientFeedError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class RetryableFeedError(ClientFeedError):
    pass


@dataclass(frozen=True)
class SSEFrame:
    event: str
    data: str
    id: str | None
    explicit_id: bool


class SSEDecoder:
    def __init__(self, *, max_frame_chars=100000, max_stream_bytes=2000000):
        self.decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
        self.buffer, self.data, self.event, self.last_id = "", [], "", None
        self.explicit_id = False
        self.frame_chars = self.stream_bytes = 0
        self.max_frame_chars, self.max_stream_bytes = max_frame_chars, max_stream_bytes

    def _line(self, line):
        if not line:
            frame = SSEFrame(self.event or "message", "\n".join(self.data), self.last_id, self.explicit_id) if self.data else None
            self.data, self.event, self.explicit_id, self.frame_chars = [], "", False, 0
            return frame
        if line.startswith(":"):
            return None
        field, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "data":
            self.data.append(value)
        elif field == "event":
            self.event = value
        elif field == "id" and "\0" not in value:
            self.last_id, self.explicit_id = value, True
        return None

    def push(self, chunk, *, final=False):
        self.stream_bytes += len(chunk)
        if self.stream_bytes > self.max_stream_bytes:
            raise ClientFeedError("feed_stream_limit")
        try:
            self.buffer += self.decoder.decode(chunk, final=final)
        except UnicodeError:
            raise RetryableFeedError("feed_utf8_incomplete_or_invalid") from None
        frames = []
        while True:
            positions = [index for char in ("\r", "\n") if (index := self.buffer.find(char)) >= 0]
            if not positions:
                break
            end = min(positions)
            if self.buffer[end] == "\r" and end+1 == len(self.buffer) and not final:
                break
            consumed = end+2 if self.buffer[end:end+2] == "\r\n" else end+1
            line, self.buffer = self.buffer[:end], self.buffer[consumed:]
            self.frame_chars += len(line)+1
            if self.frame_chars > self.max_frame_chars:
                raise ClientFeedError("feed_frame_limit")
            frame = self._line(line)
            if frame is not None:
                frames.append(frame)
        if self.frame_chars + len(self.buffer) > self.max_frame_chars:
            raise ClientFeedError("feed_frame_limit")
        # EOF without a blank line discards the pending event; the caller also
        # requires feed.end before considering this bounded stream complete.
        return frames
