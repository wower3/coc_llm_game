"""Ephemeral role-local provider context, never factual memory or player output."""

from copy import deepcopy
import json

from src_test.domain.game.director import DirectorReply
from src_test.domain.scenario.preparation import digest


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def validated_reply(reply):
    return DirectorReply.model_validate({**reply.model_dump(mode="json"), "reasoning_content":reply.reasoning_content})


def assistant_message(reply):
    # Tool-side scratch narration is not a factual observation. Preserve the
    # provider's separate opaque reasoning, not unapproved mixed narration.
    message = {"role":"assistant", "content":"" if reply.tool_calls else reply.content}
    if reply.reasoning_content is not None:
        message["reasoning_content"] = reply.reasoning_content
    if reply.tool_calls:
        message["tool_calls"] = [{"id":call.id,"type":"function","function":{"name":call.name,
            "arguments":json.dumps(call.arguments,ensure_ascii=False,allow_nan=False)}} for call in reply.tool_calls]
    return message


def redact_messages(messages):
    """Only transport loop sees opaque reasoning; evaluations retain hash/size."""
    redacted = deepcopy(messages)
    for message in redacted:
        if "reasoning_content" in message:
            value = message.pop("reasoning_content")
            message["redacted_reasoning"] = {"sha256":digest(value), "chars":len(value or "")}
    return redacted
