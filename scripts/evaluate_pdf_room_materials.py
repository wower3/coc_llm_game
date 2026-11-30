"""Run isolated default-thinking Director probes against the room review draft."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

import httpx

from scripts.review_pdf_room_materials import OUTPUT, read_material, verify
from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel


SYSTEM = """你是《追书人》的守秘人。按本局已确认位置、进度、骰点和玩家意图主持。
场景材料是当前地点的完整剧本正文，含不同走法和守秘人信息。根据本局实际发生的事使用对应段落。
需要关联场景材料时，根据目录调用 read_material。查阅提供主持依据，实际移动和发现以本局行动为准。
明骰先向玩家确认。没有实际骰点时，任何检定结果仍待确定。守秘人正文中的身份和后果按已发生的事逐步披露。
准备好时返回一个 JSON 对象，包含 decision、check、reply 三个字段。decision 可用 narrate 或 confirm_check。
confirm_check 时，check 简述检定类型和范围，否则使用 null。reply 是此刻向玩家展示的正文。"""

TOOLS = [{"name": "read_material", "description": "读取目录中某份材料的原文。",
          "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                         "required": ["name"], "additionalProperties": False}}]


def probe(draft, example, settings):
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": example["packet"]["text"]}]
    row = {"case": example["id"], "title": example["title"], "packet": example["packet"], "calls": []}
    with httpx.Client(timeout=settings.timeout_seconds, follow_redirects=False) as client:
        model = CompatibleDirectorModel(settings, client=client)
        for _ in range(4):
            started = time.monotonic()
            try:
                result = model.respond(messages, TOOLS)
            except (DirectorModelError, DirectorProtocolError, DirectorModelUnavailable) as exc:
                row["error"] = getattr(exc, "trace_code", getattr(exc, "code", type(exc).__name__))
                row["failed_call_seconds"] = round(time.monotonic() - started, 2)
                return row
            call = {"seconds": round(time.monotonic() - started, 2), "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens, "reasoning_present": result.reasoning_present, "reads": []}
            row["calls"].append(call)
            if not result.tool_calls:
                reply = result.content.strip()
                if reply.startswith("```json") and reply.endswith("```"):
                    reply = reply[len("```json"):-3].strip()
                try:
                    row["reply"] = json.loads(reply)
                except json.JSONDecodeError:
                    row["error"], row["unparsed_reply"] = "unstructured_final", result.content
                return row
            assistant = {"role": "assistant", "content": result.content, "tool_calls": []}
            if result.reasoning_content is not None:
                assistant["reasoning_content"] = result.reasoning_content
            messages.append(assistant)
            for tool in result.tool_calls:
                assistant["tool_calls"].append({"id": tool.id, "type": "function", "function": {
                    "name": tool.name, "arguments": json.dumps(tool.arguments, ensure_ascii=False)}})
                name = tool.arguments.get("name")
                try:
                    if tool.name != "read_material" or not isinstance(name, str):
                        raise ValueError("请用目录中的材料名调用 read_material。")
                    content = read_material(draft, example["packet"], name)
                    status = "ok"
                except ValueError as exc:
                    content, status = str(exc), "denied"
                call["reads"].append({"name": name, "status": status, "result": content})
                messages.append({"role": "tool", "tool_call_id": tool.id, "content": content})
    row["error"] = "probe_call_limit"
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    draft = json.loads(OUTPUT.read_text(encoding="utf-8"))
    settings = replace(load_settings().director, thinking_mode="provider_default", timeout_seconds=45.0, json_mode=False)
    if urlsplit(settings.base_url).hostname != "api.deepseek.com":
        raise ValueError("The configured Director does not use the DeepSeek API")
    settings.require_connection()
    examples = verify(draft)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda sample: probe(draft, sample, settings), examples))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"version": draft["version"], "model": settings.model,
                                      "thinking": settings.thinking_mode, "cases": results}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    for row in results:
        print(row["case"], len(row["calls"]), row.get("error", "received"))


if __name__ == "__main__":
    main()
