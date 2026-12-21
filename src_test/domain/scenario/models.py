"""Immutable draft contracts with generic reference and order validation."""

from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator, model_serializer, model_validator

from src_test.domain.game.checks import DicePlan, PercentilePlan, SanityPlan
from src_test.domain.dice.trusted import validate_check_plan


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,95}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
References = Annotated[tuple[Identifier, ...], Field(min_length=1)]


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class SourceDocument(Definition):
    id: Identifier
    path: Text
    kind: Literal["original", "synthetic"]

    @field_validator("path")
    @classmethod
    def relative_source_path(cls, value: str) -> str:
        path = PurePosixPath(value.replace("\\", "/"))
        if path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts or ":" in value:
            raise ValueError("source path must be repository-relative without traversal")
        if path.suffix.lower() not in {".txt", ".md"}:
            raise ValueError("draft sources currently support text or Markdown only")
        return path.as_posix()


class SourceExcerpt(Definition):
    id: Identifier
    document_id: Identifier
    locator: Text
    text: Text


class NPCStats(Definition):
    """Only values actually supplied by the scenario. No generated defaults."""
    hp: Annotated[int, Field(strict=True, ge=0)] | None = None
    max_hp: Annotated[int, Field(strict=True, ge=1)] | None = None
    attributes: dict[Identifier, Annotated[int, Field(strict=True, ge=0)]] | None = None
    skills: dict[Text, Annotated[int, Field(strict=True, ge=0)]] | None = None
    age: Annotated[int, Field(strict=True, ge=0)] | None = None
    gender: Text | None = None
    mp: Annotated[int, Field(strict=True, ge=0)] | None = None
    max_mp: Annotated[int, Field(strict=True, ge=0)] | None = None
    sanity: Annotated[int, Field(strict=True, ge=0)] | None = None
    luck: Annotated[int, Field(strict=True, ge=0)] | None = None

    @model_serializer(mode="wrap")
    def explicit_values(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None and v != {}}

    @model_validator(mode="after")
    def check_values(self):
        if not self.model_dump():
            raise ValueError("omit empty NPC stats")
        for current, maximum in ((self.hp, self.max_hp), (self.mp, self.max_mp)):
            if current is not None and maximum is not None and current > maximum:
                raise ValueError("current value exceeds maximum")
        return self


class EntityDefinition(Definition):
    id: Identifier
    kind: Literal["character", "creature", "location", "item"]
    name: Text
    description: Text
    source_refs: References
    npc_stats: NPCStats | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_npc(self):
        if self.npc_stats is not None and self.kind not in ("character", "creature"):
            raise ValueError("only NPCs have stats")
        return self


class PhaseDefinition(Definition):
    id: Identifier
    title: Text
    goal: Text
    completion_guidance: Text
    free_investigation: Text
    source_refs: References


class EventDefinition(Definition):
    id: Identifier
    title: Text
    phase_id: Identifier
    entity_ids: tuple[Identifier, ...] = ()
    description: Text
    critical: StrictBool = False
    occurrence: Literal["once", "repeatable"] = "once"
    source_refs: References


class OrderingConstraint(Definition):
    id: Identifier
    kind: Literal["phase", "event"]
    before_id: Identifier
    after_id: Identifier
    rationale: Text
    source_refs: References


class HiddenCheckRule(Definition):
    id: Identifier
    phase_id: Identifier
    trigger: Text
    purpose: Text
    secrecy_reason: Text
    player_view: Text
    plan: Annotated[PercentilePlan | DicePlan | SanityPlan, Field(discriminator="kind")]
    source_refs: References

    @model_validator(mode="after")
    def verified_plan(self):
        validate_check_plan(self.plan)
        return self


class SceneMaterial(Definition):
    title: Text
    description: Text
    refs: References
    map_text: str | None = None


class SceneDefinition(Definition):
    title: Text
    first: References
    directory: tuple[Identifier, ...] = ()
    entry_condition: Text
    exit_condition: Text
    source_refs: tuple[Identifier, ...] = ()


class SceneConnection(Definition):
    origin: Identifier
    destination: Identifier
    travel_requirement: Text = "无额外行程要求"
    source_refs: References


class SceneEventDefinition(Definition):
    id: Identifier
    title: Text
    entity_ids: tuple[Identifier, ...] = ()
    description: Text
    critical: StrictBool = False
    occurrence: Literal["once", "repeatable"] = "once"
    source_refs: References

    @property
    def phase_id(self):
        # Legacy readers may inspect the property; it is not a saved field.
        return None


class SceneHiddenCheckRule(Definition):
    id: Identifier
    trigger: Text
    purpose: Text
    secrecy_reason: Text
    player_view: Text
    plan: Annotated[PercentilePlan | DicePlan | SanityPlan, Field(discriminator="kind")]
    source_refs: References

    @property
    def phase_id(self):
        return None

    @model_validator(mode="after")
    def verified_plan(self):
        validate_check_plan(self.plan)
        return self


class SceneEventOrder(Definition):
    id: Identifier
    kind: Literal["event"] = "event"
    before_id: Identifier
    after_id: Identifier
    rationale: Text
    source_refs: References


class SceneScenarioPackage(Definition):
    """Versioned scene-mode package; no persisted global phase or plot router."""
    schema_version: Literal["2.0"] = "2.0"
    scenario_id: Identifier
    version: Text
    title: Text
    package_kind: Literal["scenario", "synthetic_fixture"]
    status: Literal["draft"] = "draft"
    background: Text
    sources: Annotated[tuple[SourceDocument, ...], Field(min_length=1)]
    excerpts: Annotated[tuple[SourceExcerpt, ...], Field(min_length=1)]
    entities: tuple[EntityDefinition, ...]
    events: tuple[SceneEventDefinition, ...] = ()
    constraints: tuple[SceneEventOrder, ...] = ()
    keeper_notes: tuple[Text, ...] = ()
    hidden_checks: Annotated[tuple[SceneHiddenCheckRule, ...], Field(max_length=60)] = ()
    materials: dict[Identifier, SceneMaterial]
    scenes: dict[Identifier, SceneDefinition]
    connections: tuple[SceneConnection, ...] = ()

    @property
    def phases(self):
        return ()

    def first_refs(self, scene_id):
        return tuple(dict.fromkeys(ref for key in self.scenes[scene_id].first for ref in self.materials[key].refs))

    def directory(self, scene_id, phase_id=None):
        return {key: self.materials[key] for key in self.scenes[scene_id].directory}

    def lookup_directory(self, scene_id, phase_id=None):
        return dict(self.materials)

    @model_validator(mode="after")
    def validate_definitions(self):
        groups = (self.sources, self.excerpts, self.entities, self.events, self.constraints, self.hidden_checks)
        ids = [row.id for group in groups for row in group]
        if len(ids) != len(set(ids)):
            raise ValueError("definition IDs must be globally unique inside a package")
        documents = {s.id for s in self.sources}
        excerpts = {e.id for e in self.excerpts}
        entities = {e.id for e in self.entities}
        locations = {e.id for e in self.entities if e.kind == "location"}
        events = {e.id for e in self.events}
        if set(self.scenes) != locations:
            raise ValueError("scenes must match the location definitions")
        if self.package_kind == "synthetic_fixture" and any(s.kind != "synthetic" for s in self.sources):
            raise ValueError("synthetic fixtures must label every source as synthetic")
        if self.package_kind == "scenario" and not any(s.kind == "original" for s in self.sources):
            raise ValueError("scenario draft must include an original source")
        if any(e.document_id not in documents for e in self.excerpts):
            raise ValueError("unknown source document")
        for group in (self.entities, self.events, self.constraints, self.hidden_checks, self.materials.values(), self.connections):
            for row in group:
                refs = row.refs if isinstance(row, SceneMaterial) else row.source_refs
                if not set(refs) <= excerpts:
                    raise ValueError("unknown source excerpt")
        for event in self.events:
            if not set(event.entity_ids) <= entities or len(event.entity_ids) != len(set(event.entity_ids)):
                raise ValueError("unknown or duplicate event entity")
        for scene in self.scenes.values():
            if not set(scene.source_refs) <= excerpts:
                raise ValueError("unknown scene source excerpt")
            if not set((*scene.first, *scene.directory)) <= self.materials.keys():
                raise ValueError("unknown scene material")
            if len(scene.first) != len(set(scene.first)) or len(scene.directory) != len(set(scene.directory)):
                raise ValueError("duplicate scene material")
        edges = set()
        for edge in self.connections:
            pair = (edge.origin, edge.destination)
            if edge.origin not in locations or edge.destination not in locations or edge.origin == edge.destination or pair in edges:
                raise ValueError("invalid or duplicate scene connection")
            edges.add(pair)
        graph = {}
        for order in self.constraints:
            if order.before_id not in events or order.after_id not in events:
                raise ValueError("unknown ordered event")
            graph.setdefault(order.before_id, set()).add(order.after_id)
        for node in graph:
            if _reachable(node, node, graph):
                raise ValueError("cyclic event ordering constraints")
        return self


def _reachable(start: str, end: str, graph: dict[str, set[str]]) -> bool:
    pending, visited = list(graph.get(start, ())), set()
    while pending:
        node = pending.pop()
        if node == end:
            return True
        if node not in visited:
            visited.add(node)
            pending.extend(graph.get(node, ()))
    return False


class ScenarioPackage(Definition):
    schema_version: Literal["1.0"] = "1.0"
    scenario_id: Identifier
    version: Text
    title: Text
    package_kind: Literal["scenario", "synthetic_fixture"]
    # Publication and confirmation belong to ContentService; drafts cannot self-publish.
    status: Literal["draft"] = "draft"
    background: Text
    sources: Annotated[tuple[SourceDocument, ...], Field(min_length=1)]
    excerpts: Annotated[tuple[SourceExcerpt, ...], Field(min_length=1)]
    entities: tuple[EntityDefinition, ...]
    phases: Annotated[tuple[PhaseDefinition, ...], Field(min_length=1)]
    events: tuple[EventDefinition, ...]
    constraints: tuple[OrderingConstraint, ...] = ()
    keeper_notes: tuple[Text, ...] = ()
    hidden_checks: Annotated[tuple[HiddenCheckRule, ...], Field(max_length=60)] = ()

    @model_serializer(mode="wrap")
    def preserve_legacy_package(self, handler):
        value = handler(self)
        if not self.hidden_checks:
            value.pop("hidden_checks", None)
        return value

    @model_validator(mode="after")
    def validate_definitions(self) -> "ScenarioPackage":
        groups = (self.sources, self.excerpts, self.entities, self.phases, self.events, self.constraints, self.hidden_checks)
        all_ids = [item.id for group in groups for item in group]
        if len(all_ids) != len(set(all_ids)):
            raise ValueError("definition IDs must be globally unique inside a package")
        documents = {item.id for item in self.sources}
        excerpts = {item.id for item in self.excerpts}
        entities = {item.id for item in self.entities}
        phases = {item.id for item in self.phases}
        events = {item.id: item for item in self.events}
        if self.package_kind == "synthetic_fixture" and any(s.kind != "synthetic" for s in self.sources):
            raise ValueError("synthetic fixtures must label every source as synthetic")
        if self.package_kind == "scenario" and not any(s.kind == "original" for s in self.sources):
            raise ValueError("scenario draft must include an original source")
        for excerpt in self.excerpts:
            if excerpt.document_id not in documents:
                raise ValueError(f"unknown source document: {excerpt.document_id}")
        for group in (self.entities, self.phases, self.events, self.constraints, self.hidden_checks):
            for item in group:
                if not set(item.source_refs) <= excerpts:
                    raise ValueError(f"unknown source excerpt in {item.id}")
        for check in self.hidden_checks:
            if check.phase_id not in phases:
                raise ValueError(f"unknown phase in {check.id}")
        for event in self.events:
            if event.phase_id not in phases:
                raise ValueError(f"unknown phase in {event.id}")
            if not set(event.entity_ids) <= entities:
                raise ValueError(f"unknown entity in {event.id}")
            if len(event.entity_ids) != len(set(event.entity_ids)):
                raise ValueError(f"duplicate entity reference in {event.id}")

        graphs: dict[str, dict[str, set[str]]] = {"phase": {}, "event": {}}
        for constraint in self.constraints:
            available = phases if constraint.kind == "phase" else set(events)
            if constraint.before_id not in available or constraint.after_id not in available:
                raise ValueError(f"unknown {constraint.kind} in {constraint.id}")
            graph = graphs[constraint.kind]
            graph.setdefault(constraint.before_id, set()).add(constraint.after_id)
        for kind, graph in graphs.items():
            for node in graph:
                if _reachable(node, node, graph):
                    raise ValueError(f"cyclic {kind} ordering constraints")
        # Detect a transitive event chain that runs backwards through ordered phases.
        for before in events.values():
            for after in events.values():
                if (_reachable(before.id, after.id, graphs["event"])
                        and _reachable(after.phase_id, before.phase_id, graphs["phase"])):
                    raise ValueError("event order contradicts phase order")
        return self


AnyScenarioPackage = Annotated[ScenarioPackage | SceneScenarioPackage, Field(discriminator="schema_version")]


def parse_package(value):
    return (SceneScenarioPackage if value.get("schema_version") == "2.0" else ScenarioPackage).model_validate(value)
