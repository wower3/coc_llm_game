"""Bounded calls through the project's existing compatible-chat dependency."""

import json
from pathlib import Path

from pydantic import ValidationError

from src_test.domain.scenario.preparation import (
    ChunkAnalysis, InvalidPreparationOutput, PreparationProfile, ScenarioStructureWithHiddenChecks,
    digest, validation_paths, SceneChunkAnalysis, SceneStructure,
)


PROMPT_ROOT = Path(__file__).resolve().parents[2] / "service/harness/prompts"


class PreparationModel:
    def __init__(self, settings, *, max_calls=6, chunk_chars=6000, overlap_chars=300, client=None, scene_mode=False):
        self.settings, self._client = settings, client
        self.max_output_tokens = settings.max_output_tokens
        if scene_mode:
            self.extract_prompt = (PROMPT_ROOT / "preparation_scene_extract.md").read_text(encoding="utf-8")
            self.assemble_prompt = (PROMPT_ROOT / "preparation_scene_assemble.md").read_text(encoding="utf-8")
            self.extract_schema, self.assemble_schema = SceneChunkAnalysis, SceneStructure
        else:
            self.extract_prompt = (PROMPT_ROOT / "preparation_extract.md").read_text(encoding="utf-8") + "\n关注守秘人代掷、结果保密以及以骰子确定 NPC 初始反应等条文，保留逐字依据。"
            self.assemble_prompt = (PROMPT_ROOT / "preparation_assemble.md").read_text(encoding="utf-8") + "\n" + (
                PROMPT_ROOT / "preparation_hidden_checks.md").read_text(encoding="utf-8")
            self.extract_schema, self.assemble_schema = ChunkAnalysis, ScenarioStructureWithHiddenChecks
        self.profile = PreparationProfile(model=settings.model, max_calls=max_calls, chunk_chars=chunk_chars,
            overlap_chars=overlap_chars, scene_mode=scene_mode,
            configuration_hash=digest({"model": settings.model, "endpoint": settings.base_url,
                "temperature": settings.temperature, "timeout": settings.timeout_seconds,
                "json_mode": settings.json_mode, "thinking_mode": settings.thinking_mode,
                "max_output_tokens": self.max_output_tokens}),
            prompt_hash=digest({"extract": self.extract_prompt, "assemble": self.assemble_prompt,
                "extract_schema": self.extract_schema.model_json_schema(),
                "assemble_schema": self.assemble_schema.model_json_schema()}))

    def _call(self, prompt, schema, payload):
        if self._client is None:
            self.settings.require_connection()
            from langchain_openai import ChatOpenAI
            options = {"model_kwargs":{"response_format":{"type":"json_object"}}} if self.settings.json_mode else {}
            thinking = self.settings.thinking_parameters()
            if thinking:
                options["extra_body"] = thinking
            self._client = ChatOpenAI(model=self.settings.model, api_key=self.settings.api_key,
                base_url=self.settings.base_url, temperature=self.settings.temperature,
                timeout=self.settings.timeout_seconds, max_tokens=self.max_output_tokens, max_retries=0, **options)
        from langchain_core.messages import HumanMessage, SystemMessage
        request_text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(request_text) > 220000:
            raise InvalidPreparationOutput(paths=("model_input_limit",))
        try:
            result = self._client.invoke([SystemMessage(content=prompt + "\nJSON Schema:\n"
                + json.dumps(schema.model_json_schema(), ensure_ascii=False)), HumanMessage(content=request_text)])
        except Exception as error:
            if getattr(error, "status_code", None) in (400, 401, 403, 404, 422):
                # Account/configuration/request rejection cannot be fixed by repeating the same call.
                raise InvalidPreparationOutput("model_unavailable", ("provider_rejected_request",)) from None
            raise
        content = result.content
        if not isinstance(content, str) or len(content) > 150000:
            raise InvalidPreparationOutput(paths=("model_output_limit",))
        try:
            data = json.loads(content)
        except (ValueError, RecursionError):
            raise InvalidPreparationOutput(paths=("json_object_required",)) from None
        try:
            return schema.model_validate(data)
        except ValidationError as error:
            raise InvalidPreparationOutput(paths=validation_paths(error)) from None

    def _require_profile(self, task):
        if task.profile != self.profile:
            raise InvalidPreparationOutput("profile_changed", ("current_profile_required",))

    def extract(self, task, chunk):
        self._require_profile(task)
        return self._call(self.extract_prompt, self.extract_schema, {"task_title": task.request.title,
            "chunk": chunk.model_dump(), "previous_validation_paths": task.validation_paths})

    def assemble(self, task, context):
        self._require_profile(task)
        return self._call(self.assemble_prompt, self.assemble_schema, {"task_title": task.request.title,
            "materials": context, "previous_validation_paths": task.validation_paths})
