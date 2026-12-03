"""Bounded calls through the project's existing compatible-chat dependency."""

# CHG-291: retained text only while physical cleanup is blocked; no historical method API.
raise ImportError("Historical preparation methods are retired; use the current PreparationModel")

import json
from pathlib import Path

from pydantic import ValidationError

from src_test.domain.scenario.preparation import (
    ChunkAnalysis, InvalidPreparationOutput, PreparationProfile, ScenarioStructure, ScenarioStructureWithHiddenChecks,
    digest, validation_paths, SceneChunkAnalysis, SceneStructure,
)


PROMPT_ROOT = Path(__file__).resolve().parents[1] / "src_test/service/harness/prompts"


class PreparationModel:
    def __init__(self, settings, *, max_calls=6, chunk_chars=6000, overlap_chars=300, client=None, scene_mode=False):
        self.settings, self._client = settings, client
        self.extract_prompt = (PROMPT_ROOT / "preparation_extract.md").read_text(encoding="utf-8")
        self.assemble_prompt = (PROMPT_ROOT / "preparation_assemble.md").read_text(encoding="utf-8")
        self.max_output_tokens = settings.max_output_tokens
        self.legacy_profile = PreparationProfile(model=settings.model, max_calls=max_calls, chunk_chars=chunk_chars,
            overlap_chars=overlap_chars, configuration_hash=digest({"model": settings.model,
                "endpoint": settings.base_url, "temperature": settings.temperature,
                "timeout": settings.timeout_seconds, "json_mode":settings.json_mode,
                "thinking_mode":settings.thinking_mode, "max_output_tokens": self.max_output_tokens}),
            prompt_hash=digest({"extract": self.extract_prompt, "assemble": self.assemble_prompt,
                "extract_schema": ChunkAnalysis.model_json_schema(), "assemble_schema": ScenarioStructure.model_json_schema()}))
        self.extract_with_checks = self.extract_prompt + "\n关注守秘人代掷、结果保密以及以骰子确定 NPC 初始反应等条文，保留逐字依据。"
        self.assemble_with_checks = self.assemble_prompt + "\n" + (
            PROMPT_ROOT / "preparation_hidden_checks.md").read_text(encoding="utf-8")
        self.profile = self.legacy_profile.model_copy(update={"prompt_hash": digest({
            "extract": self.extract_with_checks, "assemble": self.assemble_with_checks,
            "extract_schema": ChunkAnalysis.model_json_schema(),
            "assemble_schema": ScenarioStructureWithHiddenChecks.model_json_schema(),
        })})
        self.phase_profile = self.profile
        self.legacy_profiles = ()
        self.scene_extract_prompt = (PROMPT_ROOT / "preparation_scene_extract.md").read_text(encoding="utf-8")
        self.scene_assemble_prompt = (PROMPT_ROOT / "preparation_scene_assemble.md").read_text(encoding="utf-8")
        self.legacy_scene_extract_prompt = self.scene_extract_prompt
        self.legacy_scene_assemble_prompt = self.scene_assemble_prompt
        self.legacy_scene_profile = self.phase_profile.model_copy(update={"scene_mode":True,"prompt_hash":digest({
            "extract":self.scene_extract_prompt,"assemble":self.scene_assemble_prompt,
            "extract_schema":SceneChunkAnalysis.model_json_schema(),"assemble_schema":SceneStructure.model_json_schema()})})
        self.scene_prompts = {self.legacy_scene_profile.prompt_hash:
                             (self.legacy_scene_extract_prompt,self.legacy_scene_assemble_prompt)}
        if scene_mode:
            self.scene_extract_prompt = (PROMPT_ROOT / "preparation_scene_extract_v2.md").read_text(encoding="utf-8")
            self.scene_assemble_prompt = (PROMPT_ROOT / "preparation_scene_assemble_v2.md").read_text(encoding="utf-8")
            self.permission_scene_profile = self.phase_profile.model_copy(update={"scene_mode":True,"prompt_hash":digest({
                "extract":self.scene_extract_prompt,"assemble":self.scene_assemble_prompt,
                "extract_schema":SceneChunkAnalysis.model_json_schema(),"assemble_schema":SceneStructure.model_json_schema()})})
            self.scene_prompts[self.permission_scene_profile.prompt_hash] = (self.scene_extract_prompt,self.scene_assemble_prompt)
            self.legacy_profiles = (self.phase_profile,self.legacy_scene_profile,self.permission_scene_profile)
            self.scene_extract_prompt = (PROMPT_ROOT / "preparation_scene_extract_v3.md").read_text(encoding="utf-8")
            self.scene_assemble_prompt = (PROMPT_ROOT / "preparation_scene_assemble_v3.md").read_text(encoding="utf-8")
            self.profile = self.profile.model_copy(update={"scene_mode":True,"prompt_hash":digest({
                "extract":self.scene_extract_prompt,"assemble":self.scene_assemble_prompt,
                "extract_schema":SceneChunkAnalysis.model_json_schema(),"assemble_schema":SceneStructure.model_json_schema()})})
            self.scene_prompts[self.profile.prompt_hash] = (self.scene_extract_prompt,self.scene_assemble_prompt)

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

    def extract(self, task, chunk):
        if task.profile.scene_mode:
            prompt = self.scene_prompts[task.profile.prompt_hash][0]
            return self._call(prompt,SceneChunkAnalysis,{"task_title":task.request.title,
                "chunk":chunk.model_dump(),"previous_validation_paths":task.validation_paths})
        prompt = self.extract_prompt if task.profile.prompt_hash == self.legacy_profile.prompt_hash else self.extract_with_checks
        return self._call(prompt, ChunkAnalysis, {"task_title": task.request.title,
            "chunk": chunk.model_dump(), "previous_validation_paths": task.validation_paths})

    def assemble(self, task, context):
        if task.profile.scene_mode:
            prompt = self.scene_prompts[task.profile.prompt_hash][1]
            return self._call(prompt,SceneStructure,{"task_title":task.request.title,
                "materials":context,"previous_validation_paths":task.validation_paths})
        legacy = task.profile.prompt_hash == self.legacy_profile.prompt_hash
        prompt, schema = ((self.assemble_prompt, ScenarioStructure) if legacy else
                          (self.assemble_with_checks, ScenarioStructureWithHiddenChecks))
        return self._call(prompt, schema, {"task_title": task.request.title,
            "materials": context, "previous_validation_paths": task.validation_paths})
