"""Preparation records cannot represent a live room or a published scenario."""

from hashlib import sha256
import json
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, StringConstraints, field_validator, model_validator

from src_test.domain.game.access import AccessUnitOfWork
from src_test.domain.game.contracts import Contract, RecordID, Version
from .models import (
    EntityDefinition, EventDefinition, HiddenCheckRule, Identifier, OrderingConstraint, PhaseDefinition,
    ScenarioPackage, SourceDocument, SourceExcerpt, AnyScenarioPackage, SceneDefinition, SceneConnection,
    SceneEventDefinition, SceneEventOrder, SceneHiddenCheckRule,
)


ShortText = Annotated[str, Field(min_length=1, max_length=2000)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def digest(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


class SourceInput(SourceDocument):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)
    text: Annotated[str, Field(min_length=1, max_length=200000, repr=False)]

    @field_validator("path")
    @classmethod
    def usable_snapshot_path(cls, value):
        if any(PureWindowsPath(part).is_reserved() for part in value.split("/")):
            raise ValueError("reserved source path")
        if value.split("/")[0].casefold() in ("scenario.json", "review.json"):
            raise ValueError("source path conflicts with draft artifacts")
        return value


class PreparationRequest(Contract):
    request_id: RecordID
    scenario_id: Identifier
    version: Annotated[str, Field(min_length=1, max_length=128)]
    title: Annotated[str, Field(min_length=1, max_length=256)]
    sources: Annotated[tuple[SourceInput, ...], Field(min_length=1, max_length=20, repr=False)]

    @model_validator(mode="after")
    def unique_bounded_sources(self):
        if len({s.id for s in self.sources}) != len(self.sources):
            raise ValueError("duplicate document id")
        if len({s.path for s in self.sources}) != len(self.sources):
            raise ValueError("duplicate source path")
        paths = {s.path.casefold() for s in self.sources}
        if len(paths) != len(self.sources) or any(str(parent) in paths for path in paths for parent in PurePosixPath(path).parents):
            raise ValueError("source paths collide on the export filesystem")
        if sum(len(s.text) for s in self.sources) > 400000:
            raise ValueError("source snapshot exceeds preparation limit")
        if not any(s.text.strip() for s in self.sources):
            raise ValueError("empty sources")
        return self


class PreparationProfile(Contract):
    model: RecordID
    configuration_hash: Digest
    prompt_hash: Digest
    chunk_chars: Annotated[int, Field(strict=True, ge=256, le=16000)] = 6000
    overlap_chars: Annotated[int, Field(strict=True, ge=0, le=1000)] = 300
    max_calls: Annotated[int, Field(strict=True, ge=2, le=100)] = 6
    max_attempts: Annotated[int, Field(strict=True, ge=1, le=5)] = 3
    scene_mode: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def overlap_fits(self):
        if self.overlap_chars >= self.chunk_chars:
            raise ValueError("overlap must be smaller than chunk")
        return self


class SourceChunk(Contract):
    index: Version
    document_id: Identifier
    source_hash: Digest
    start: Version
    end: Version
    text: str = Field(repr=False)


def split_sources(request: PreparationRequest, profile: PreparationProfile) -> tuple[SourceChunk, ...]:
    chunks = []
    for source in request.sources:
        start = 0
        while start < len(source.text):
            end = min(start + profile.chunk_chars, len(source.text))
            # Boundaries organize reading only; they never create narrative phases.
            chunks.append(SourceChunk(index=len(chunks), document_id=source.id,
                source_hash=sha256(source.text.encode()).hexdigest(), start=start, end=end, text=source.text[start:end]))
            if end == len(source.text):
                break
            start = end - profile.overlap_chars
    return tuple(chunks)


class Finding(Contract):
    kind: Literal["background", "entity", "phase", "event", "ordering", "keeper_note"]
    statement: Annotated[str, Field(min_length=1, max_length=1000)]
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    basis: Literal["explicit", "inferred", "uncertain"]


class ChunkAnalysis(Contract):
    summary: ShortText
    findings: Annotated[tuple[Finding, ...], Field(max_length=16)] = ()
    open_questions: Annotated[tuple[ShortText, ...], Field(max_length=12)] = ()


class ReviewIssue(Contract):
    severity: Literal["blocking", "question", "notice"]
    statement: ShortText
    source_refs: tuple[Identifier, ...] = ()


class ScenarioStructure(Contract):
    """Model controls interpretation, but not source identity or publication status."""
    background: Annotated[str, Field(min_length=1, max_length=12000)]
    entities: Annotated[tuple[EntityDefinition, ...], Field(max_length=150)] = ()
    phases: Annotated[tuple[PhaseDefinition, ...], Field(min_length=1, max_length=50)]
    events: Annotated[tuple[EventDefinition, ...], Field(max_length=200)] = ()
    constraints: Annotated[tuple[OrderingConstraint, ...], Field(max_length=200)] = ()
    keeper_notes: Annotated[tuple[ShortText, ...], Field(max_length=60)] = ()
    review_issues: Annotated[tuple[ReviewIssue, ...], Field(max_length=60)] = ()


class ScenarioStructureWithHiddenChecks(ScenarioStructure):
    hidden_checks: Annotated[tuple[HiddenCheckRule, ...], Field(max_length=60)] = ()


class SceneFinding(Finding):
    kind: Literal["background", "entity", "event", "ordering", "keeper_note"]


class SceneChunkAnalysis(ChunkAnalysis):
    findings: Annotated[tuple[SceneFinding, ...], Field(max_length=16)] = ()


class MaterialLineRange(Contract):
    document_id: Identifier
    first_line: int = Field(strict=True, ge=1)
    last_line: int = Field(strict=True, ge=1)

    @model_validator(mode="after")
    def ordered(self):
        if self.last_line < self.first_line:
            raise ValueError("material line range runs backwards")
        return self


class PreparedSceneMaterial(Contract):
    title: ShortText
    description: ShortText
    ranges: Annotated[tuple[MaterialLineRange, ...], Field(min_length=1, max_length=30)]
    map_text: str | None = None


class SceneStructure(Contract):
    background: Annotated[str, Field(min_length=1, max_length=12000)]
    entities: Annotated[tuple[EntityDefinition, ...], Field(max_length=150)] = ()
    events: Annotated[tuple[SceneEventDefinition, ...], Field(max_length=200)] = ()
    constraints: Annotated[tuple[SceneEventOrder, ...], Field(max_length=200)] = ()
    keeper_notes: Annotated[tuple[ShortText, ...], Field(max_length=60)] = ()
    hidden_checks: Annotated[tuple[SceneHiddenCheckRule, ...], Field(max_length=60)] = ()
    scenes: dict[Identifier, SceneDefinition] = Field(min_length=1, max_length=150)
    materials: dict[Identifier, PreparedSceneMaterial] = Field(min_length=1, max_length=150)
    connections: Annotated[tuple[SceneConnection, ...], Field(max_length=2000)] = ()
    review_issues: Annotated[tuple[ReviewIssue, ...], Field(max_length=60)] = ()


def assemble_scene_materials(structure, sources, existing_excerpts):
    """Copy complete source lines, never ask a model to reproduce body text."""
    documents = {s.id:s.text.splitlines(keepends=True) for s in sources}
    excerpts, materials = list(existing_excerpts), {}
    for key, material in structure.materials.items():
        refs = []
        for index, span in enumerate(material.ranges):
            lines = documents.get(span.document_id)
            if lines is None or span.last_line > len(lines):
                raise InvalidPreparationOutput(paths=("materials.ranges.unavailable_lines",))
            ref = "material-" + digest([key,index,span.model_dump()])[:32]
            excerpts.append(SourceExcerpt(id=ref, document_id=span.document_id,
                locator=f"{material.title} lines {span.first_line}-{span.last_line}",
                text="".join(lines[span.first_line-1:span.last_line])))
            refs.append(ref)
        materials[key] = {"title":material.title,"description":material.description,"refs":refs,"map_text":material.map_text}
    return tuple(excerpts), materials


class PreparedDraft(Contract):
    package: AnyScenarioPackage
    review_issues: tuple[ReviewIssue, ...]
    source_hashes: dict[Identifier, Digest]
    analysis_notes: tuple["AnalysisReviewRecord", ...] = ()
    human_confirmed: Literal[False] = False


class AnalysisReviewRecord(Contract):
    chunk_index: Version
    document_id: Identifier
    analysis: ChunkAnalysis
    excerpt_ids: tuple[Identifier, ...]


class PreparationTask(Contract):
    task_id: RecordID
    owner_user_id: RecordID
    request: PreparationRequest = Field(repr=False)
    request_hash: Digest
    profile: PreparationProfile
    status: Literal["queued", "processing", "awaiting_review", "failed", "cancelled"] = "queued"
    revision: Version = 0
    next_chunk: Version = 0
    chunk_count: Version
    model_calls: Version = 0
    attempts: Version = 0
    available_at: Version
    lease_id: RecordID | None = None
    worker_id: RecordID | None = None
    lease_until: Version | None = None
    draft_hash: Digest | None = None
    error_code: Literal["model_failure", "model_unavailable", "invalid_output", "invalid_source", "budget_exhausted", "attempts_exhausted", "owner_inactive", "profile_changed"] | None = None
    validation_paths: tuple[str, ...] = ()

    @property
    def step_key(self):
        return f"chunk-{self.next_chunk:04d}" if self.next_chunk < self.chunk_count else "draft"

    @model_validator(mode="after")
    def consistent_progress(self):
        if self.request_hash != digest({"request": self.request.model_dump(), "profile": self.profile.model_dump()}):
            raise ValueError("immutable preparation input hash differs")
        lease = (self.lease_id, self.worker_id, self.lease_until)
        if (self.status == "processing" and any(v is None for v in lease)
                or self.status != "processing" and any(v is not None for v in lease)):
            raise ValueError("lease and lifecycle differ")
        if self.next_chunk > self.chunk_count or self.chunk_count < 1:
            raise ValueError("invalid chunk cursor")
        if self.model_calls > self.profile.max_calls or self.attempts > self.profile.max_attempts:
            raise ValueError("call budget exceeded")
        if (self.status == "awaiting_review") != (self.draft_hash is not None):
            raise ValueError("only reviewable drafts have a content hash")
        return self


class PreparationResult(Contract):
    task_id: RecordID
    step_key: RecordID
    lease_id: RecordID
    content_hash: Digest
    payload: dict = Field(repr=False)


class PreparationView(Contract):
    task_id: RecordID
    scenario_id: Identifier
    version: str
    status: str
    revision: Version
    completed_chunks: Version
    total_chunks: Version
    model_calls: Version
    max_calls: Version
    draft_hash: Digest | None
    error_code: str | None
    validation_paths: tuple[str, ...]


class PreparationConflict(RuntimeError):
    pass


class PreparationCatalogView(PreparationView):
    title: str


class InvalidPreparationOutput(ValueError):
    def __init__(self, code="invalid_output", paths=()):
        super().__init__(code)
        self.code, self.paths = code, tuple(paths)[:20]


def validation_paths(error):
    """Only schema field names and positions, never submitted values or extra keys."""
    known = {"background", "entities", "phases", "events", "constraints", "keeper_notes", "review_issues",
        "findings", "summary", "open_questions", "id", "phase_id", "entity_ids", "title", "description",
        "source_refs", "critical", "occurrence", "kind", "statement", "basis", "quote", "severity",
        "before_id", "after_id", "rationale", "name", "goal", "completion_guidance", "free_investigation",
        "hidden_checks", "trigger", "purpose", "secrecy_reason", "player_view", "plan", "field",
        "difficulty", "expression", "key", "bonus", "penalty", "success_loss", "failure_loss",
        "scenes", "materials", "connections", "entry_condition", "exit_condition", "first", "directory",
        "refs", "ranges", "document_id", "first_line", "last_line", "map_text", "origin", "destination", "travel_requirement"}
    return tuple(".".join(str(part) if isinstance(part, int) or part in known else "unknown_field"
        for part in item["loc"][:8]) or "structure" for item in error.errors(include_input=False, include_url=False)[:20])


def analysis_excerpts(chunk: SourceChunk, analysis: ChunkAnalysis) -> tuple[SourceExcerpt, ...]:
    result = []
    for i, finding in enumerate(analysis.findings):
        offset = chunk.text.find(finding.quote)
        if offset < 0:
            raise InvalidPreparationOutput("invalid_source", (f"findings.{i}.quote",))
        start = chunk.start + offset
        result.append(SourceExcerpt(id=f"prep_quote_{chunk.index}_{i}", document_id=chunk.document_id,
            locator=f"chars {start}:{start + len(finding.quote)}", text=finding.quote))
    return tuple(result)


class Preparations(Protocol):
    def now(self) -> int: ...
    def owner(self, task_id: str) -> str | None: ...
    def add(self, record: PreparationTask) -> None: ...
    def get(self, task_id: str) -> PreparationTask | None: ...
    def by_request(self, owner: str, request_id: str) -> PreparationTask | None: ...
    def list(self, owner: str, *, after_id: str = '', limit: int = 50) -> tuple[PreparationTask, ...]: ...
    def save(self, record: PreparationTask, *, expected_revision: int) -> None: ...
    def due(self, *, limit: int = 20) -> tuple[str, ...]: ...
    def result(self, task_id: str, step_key: str) -> PreparationResult | None: ...
    def add_result(self, result: PreparationResult) -> None: ...
    def results(self, task_id: str) -> tuple[PreparationResult, ...]: ...


class PreparationUnitOfWork(AccessUnitOfWork, Protocol):
    preparations: Preparations
