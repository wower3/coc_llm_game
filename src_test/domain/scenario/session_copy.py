"""Full per-game decomposition; conditions are mutable only in this copy."""
from typing import Literal
from pydantic import Field, model_validator

from src_test.domain.game.contracts import Contract, RecordID, Version
from .models import SceneScenarioPackage, SceneDefinition, Text, Identifier
from .preparation import Digest, digest


class SceneConditionEvaluation(Contract):
    scene_id: Identifier
    entry_condition: Text
    exit_condition: Text
    reason: Text
    source_refs: tuple[Identifier, ...] = ()


class SceneConditionResult(Contract):
    evaluations: tuple[SceneConditionEvaluation, SceneConditionEvaluation]

    @model_validator(mode="after")
    def distinct_scenes(self):
        if self.evaluations[0].scene_id == self.evaluations[1].scene_id:
            raise ValueError("condition result must contain two distinct scenes")
        return self


class ConditionAudit(Contract):
    turn_id: RecordID
    proposal_hash: Digest
    previous_revision: Version
    evaluations: tuple[SceneConditionEvaluation, SceneConditionEvaluation]


class PathSceneConditionResult(Contract):
    evaluations: tuple[SceneConditionEvaluation, ...] = Field(min_length=2, max_length=64)

    @model_validator(mode="after")
    def distinct_scenes(self):
        if len({e.scene_id for e in self.evaluations}) != len(self.evaluations):
            raise ValueError("duplicate scene condition evaluation")
        return self


class PathConditionAudit(ConditionAudit):
    evaluations: tuple[SceneConditionEvaluation, ...] = Field(min_length=2, max_length=64)


class RuntimeSceneDefinition(SceneDefinition):
    # None preserves the exact serialization/hash of pre-visited saved copies.
    visited: bool | None = Field(default=None, exclude_if=lambda value: value is None)


class RuntimeScenePackage(SceneScenarioPackage):
    scenes: dict[Identifier, RuntimeSceneDefinition]


class SessionScenarioCopy(Contract):
    schema_version: Literal["session-scenario-copy-1"] = "session-scenario-copy-1"
    copy_id: RecordID
    session_id: RecordID
    source_scenario_version: str
    source_bundle_hash: Digest
    revision: Version = 0
    decomposition: RuntimeScenePackage
    audits: tuple[ConditionAudit | PathConditionAudit, ...] = ()

    @property
    def content_hash(self):
        return digest(self.model_dump(mode="json"))

    def evaluate(self, *, origin, destination, result, turn_id, proposal_hash, path=None):
        kind = PathSceneConditionResult if path is not None else SceneConditionResult
        result = kind.model_validate(result.model_dump(mode="json"))
        expected = set(path) if path is not None else {origin, destination}
        if len(expected) < 2 or {e.scene_id for e in result.evaluations} != expected:
            raise ValueError("condition result must match the actual origin and destination")
        refs = {e.id for e in self.decomposition.excerpts}
        values = self.decomposition.model_dump(mode="json")
        for row in result.evaluations:
            if not set(row.source_refs) <= refs:
                raise ValueError("condition result cites an unavailable source")
            scene = values["scenes"][row.scene_id]
            scene.update(entry_condition=row.entry_condition, exit_condition=row.exit_condition)
        updated = RuntimeScenePackage.model_validate(values)
        audit = (PathConditionAudit if path is not None else ConditionAudit)(turn_id=turn_id, proposal_hash=proposal_hash, previous_revision=self.revision,
                               evaluations=result.evaluations)
        return self.model_copy(update={"revision": self.revision + 1, "decomposition": updated,
                                       "audits": (*self.audits, audit)})


COPY_KEY = "scenario-copy"


class SceneBundleView:
    """Read-only adapter over the full local copy, keeping original source binding."""
    def __init__(self, original, decomposition):
        from types import SimpleNamespace
        self.definition, self.sources, self.bundle_hash = decomposition, original.sources, original.bundle_hash
        self.materials = decomposition.materials
        self.scenes = {key: SimpleNamespace(first_refs=decomposition.first_refs(key), title=value.title)
                       for key, value in decomposition.scenes.items()}

    def directory(self, room_id, phase_id=None):
        return self.definition.directory(room_id)

    def lookup_directory(self, room_id, phase_id=None):
        return self.definition.lookup_directory(room_id)
