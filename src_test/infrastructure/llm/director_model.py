"""Lazy standard-chat HTTP adapter with private thinking/tool continuation.

The installed generic SDK strips reasoning_content. Use the existing HTTP
dependency directly, with bounded pre-send connection recovery, no redirects,
streaming or reasoning logs.
"""

import json
from contextvars import ContextVar

import httpx
from pydantic import ValidationError

from src_test.domain.game.director import (
    DirectorModelError, DirectorModelUnavailable, DirectorProtocolError, DirectorReply, DirectorToolCall,
)
from src_test.domain.scenario.preparation import digest
from .connection_retry import BACKOFF_SECONDS, CONNECT_TIMEOUT_CAP, MAX_ATTEMPTS, post_with_connection_retry


PARSE_FAILURE_REASONS = {
    json.JSONDecodeError: "json_syntax",
    UnicodeDecodeError: "invalid_encoding",
    ValidationError: "schema_validation",
    KeyError: "missing_field",
    IndexError: "missing_choice",
    TypeError: "invalid_type",
    AttributeError: "invalid_type",
    ValueError: "invalid_value",
}


class CompatibleDirectorModel:
    def __init__(self, settings, *, max_output_tokens=None, client=None):
        self.settings, self._client = settings, client
        self._transport_diagnostics = ContextVar('model_transport_diagnostics', default={})
        self.model, self.timeout_seconds = settings.model, settings.timeout_seconds
        self.max_output_tokens = settings.max_output_tokens if max_output_tokens is None else max_output_tokens
        if type(self.max_output_tokens) is not int or not 256 <= self.max_output_tokens <= 65536:
            raise ValueError("invalid output token budget")
        self.configuration_hash = digest({"model":settings.model,"endpoint":settings.base_url,
            "temperature":settings.temperature,"timeout":settings.timeout_seconds,"json_mode":settings.json_mode,
            "thinking_mode":settings.thinking_mode,"max_output_tokens":self.max_output_tokens,
            "adapter":"standard-chat-tools-6-connect-retry", "connection_attempts":MAX_ATTEMPTS,
            "connect_backoff_seconds":BACKOFF_SECONDS,"connect_timeout_cap":CONNECT_TIMEOUT_CAP,
            "retry_boundary":"trace_confirmed_before_HTTP_send"})

    @property
    def last_transport_diagnostics(self):
        return dict(self._transport_diagnostics.get())

    def request_payload(self, messages, tools):
        # A tool-free assistant reply is a normal chat message. Some callers
        # durably store optional calls as []/None; APIs require this field to
        # be absent instead. Normalize only the wire copy, preserving evidence.
        wire_messages=[]
        for message in messages:
            wire=dict(message)
            if wire.get("role")=="assistant" and (wire.get("tool_calls") is None or wire.get("tool_calls")==[]):
                wire.pop("tool_calls",None)
            wire_messages.append(wire)
        payload = {"model":self.model,"messages":wire_messages,"temperature":self.settings.temperature,
                   "max_tokens":self.max_output_tokens,"stream":False}
        if tools:
            payload["tools"] = [tool if tool.get("type")=="function" else {"type":"function","function":tool}
                                for tool in tools]
        if self.settings.json_mode:
            payload["response_format"] = {"type":"json_object"}
        payload.update(self.settings.thinking_parameters())
        return payload

    def respond(self, messages, tools):
        self._transport_diagnostics.set({})
        try:
            self.settings.require_connection()
        except ValueError:
            raise DirectorModelUnavailable("model connection is not configured") from None
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout_seconds, follow_redirects=False)
        payload = self.request_payload(messages, tools)
        try:
            body = json.dumps(payload,ensure_ascii=False,allow_nan=False)
            response = post_with_connection_retry(self._client, self.settings.base_url.rstrip("/")+"/chat/completions",
                headers={"Authorization":"Bearer "+self.settings.api_key,"Content-Type":"application/json"},
                content=body.encode("utf-8"),timeout_seconds=self.timeout_seconds,
                observe=lambda value:self._transport_diagnostics.set(dict(value)))
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in (400,401,403,404,422):
                raise DirectorModelUnavailable("provider rejected model configuration or request") from None
            code = "provider_rate_limited" if status==429 else "provider_server_error" if status>=500 else "model_request_failed"
            raise DirectorModelError(code=code) from None
        except (ValueError,TypeError):
            raise DirectorModelError(code="adapter_request_protocol") from None
        stage, tool_index = "response_json", None
        try:
            data = response.json()
            stage = "response_choice"
            choice = data["choices"][0]
            if choice.get("finish_reason")=="length":
                stage = "truncated_metadata"
                message=choice.get("message") or {}
                usage=data.get("usage") or {}
                details=usage.get("completion_tokens_details") or {}
                raise DirectorModelError(code="model_output_truncated",diagnostics={
                    "finish_reason":"length","max_output_tokens":self.max_output_tokens,
                    "input_tokens":usage.get("prompt_tokens"),"output_tokens":usage.get("completion_tokens"),
                    "reasoning_tokens":details.get("reasoning_tokens"),
                    "reasoning_present":bool(message.get("reasoning_content"))})
            stage = "assistant_message"
            message = choice["message"]
            content = message.get("content")
            stage = "assistant_content"
            if content is None:
                content = ""
            if not isinstance(content,str):
                raise ValueError("text required")
            stage = "tool_call"
            calls = []
            for tool_index, call in enumerate(message.get("tool_calls") or ()):
                stage = "tool_call"
                call_id, function = call["id"], call["function"]
                name, encoded_arguments = function["name"], function["arguments"]
                stage = "tool_arguments_json"
                arguments = json.loads(encoded_arguments)
                stage = "tool_arguments_shape"
                if not isinstance(arguments, dict):
                    raise ValueError("tool arguments must be a JSON object")
                stage = "tool_fields"
                calls.append(DirectorToolCall(id=call_id, name=name, arguments=arguments))
            stage = "usage_metadata"
            reasoning = message.get("reasoning_content")
            usage = data.get("usage") or {}
            details = usage.get("completion_tokens_details") or {}
            input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens")
            reasoning_tokens = details.get("reasoning_tokens")
            cache_usage = {key: usage[key] for key in ("prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
                           if type(usage.get(key)) is int and usage[key] >= 0}
            if cache_usage:
                self._transport_diagnostics.set({**self.last_transport_diagnostics, **cache_usage})
            stage = "reply_fields"
            result = DirectorReply(content=content,tool_calls=tuple(calls),reasoning_content=reasoning,
                reasoning_present=bool(reasoning),reasoning_tokens=reasoning_tokens,
                input_tokens=input_tokens,output_tokens=output_tokens)
            stage = "reply_serialization"
            json.dumps(result.model_dump(mode="json"),allow_nan=False)
            return result
        except tuple(PARSE_FAILURE_REASONS) as error:
            reason = next(value for kind, value in PARSE_FAILURE_REASONS.items() if isinstance(error, kind))
            raise DirectorProtocolError("invalid native model reply", stage=stage, reason=reason,
                                        tool_index=tool_index) from None
