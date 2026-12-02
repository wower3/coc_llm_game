"""Confirmed source bundles and immutable releases, separate from live progress."""

from datetime import date
from hashlib import sha256
from typing import Annotated, Literal, Protocol

from pydantic import Field, StrictBool, field_validator, model_serializer, model_validator

from src_test.domain.game.access import AccessUnitOfWork
from src_test.domain.game.contracts import Contract, RecordID, Version
from .models import AnyScenarioPackage, Identifier, ScenarioPackage, SourceDocument, SceneScenarioPackage
from .preparation import Digest, digest


class SourceStamp(Contract):
    id: Identifier
    path: str
    file_sha256: Digest
    text_sha256: Digest

    @field_validator("path")
    @classmethod
    def safe_source_path(cls, value):
        return SourceDocument.relative_source_path(value)


class ConfirmationEvidence(Contract):
    kind: Literal["user_message", "authenticated_review"]
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    context: Annotated[str, Field(min_length=1, max_length=4000)]
    review_request_reference: RecordID


class HumanConfirmation(Contract):
    """Trusted confirmation record; HTTP actions construct it on the server."""
    schema_version: Literal["human-confirmation-1"] = "human-confirmation-1"
    confirmation_id: RecordID
    scenario_id: Identifier
    version: RecordID
    package_content_sha256: Digest
    package_file_sha256: Digest
    source_files: Annotated[tuple[SourceStamp, ...], Field(min_length=1, max_length=20)]
    scope: Literal["slice", "full_scenario"]
    reviewer_reference: RecordID
    confirmed_on: str
    evidence: ConfirmationEvidence
    human_confirmed: StrictBool

    @field_validator("confirmed_on")
    @classmethod
    def valid_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("confirmation date must use ISO format")
        return value

    @model_validator(mode="after")
    def real_confirmation_required(self):
        if not self.human_confirmed:
            raise ValueError("content has not been confirmed")
        if len({s.id for s in self.source_files}) != len(self.source_files):
            raise ValueError("duplicate confirmed source")
        return self


class ReleasedSource(Contract):
    document: SourceDocument
    text: Annotated[str, Field(min_length=1, max_length=400000, repr=False)]
    file_sha256: Digest
    text_sha256: Digest

    @model_validator(mode="after")
    def exact_snapshot(self):
        if sha256(self.text.encode()).hexdigest() != self.text_sha256:
            raise ValueError("source text hash changed")
        return self


class ConfirmedScenario(Contract):
    """Keeps the reviewed draft bytes/meaning; release authority lives in the registry."""
    definition: AnyScenarioPackage
    confirmation: HumanConfirmation
    sources: Annotated[tuple[ReleasedSource, ...], Field(min_length=1, max_length=20, repr=False)]

    @property
    def bundle_hash(self):
        return digest({"definition":self.definition.model_dump(mode="json"),
            "confirmation":self.confirmation.model_dump(mode="json"),
            "sources":[s.model_dump(mode="json",exclude={"text"}) for s in self.sources]})

    @model_validator(mode="after")
    def confirmed_content_and_sources(self):
        package, confirmation = self.definition, self.confirmation
        if ((package.scenario_id,package.version) != (confirmation.scenario_id,confirmation.version)
                or digest(package.model_dump(mode="json")) != confirmation.package_content_sha256):
            raise ValueError("reviewed definition differs from confirmation")
        snapshots={s.document.id:s for s in self.sources}
        stamps={s.id:s for s in confirmation.source_files}
        if (len(snapshots)!=len(self.sources) or set(snapshots)!=set(stamps)
                or set(snapshots)!={s.id for s in package.sources}):
            raise ValueError("source set differs from reviewed sources")
        for source in package.sources:
            snapshot,stamp=snapshots[source.id],stamps[source.id]
            if (source != snapshot.document or source.path!=stamp.path
                    or snapshot.file_sha256!=stamp.file_sha256 or snapshot.text_sha256!=stamp.text_sha256):
                raise ValueError("source identity or hash differs from confirmation")
        for excerpt in package.excerpts:
            if excerpt.text not in snapshots[excerpt.document_id].text:
                raise ValueError("quote does not match saved source")
        return self


class TrialScene(Contract):
    first_refs: tuple[Identifier, ...]
    guidance: str


class PDFTrialBundle(Contract):
    """A source-bound draft for isolated playtesting.

    A bundle carries the pinned transcript plus at most one file of summarised
    materials, so every body text stays checkable against the document it names.
    """

    kind: Literal["pdf_playtest"] = "pdf_playtest"
    pdf_sha256: Digest
    decomposition_sha256: Digest
    definition: ScenarioPackage
    sources: tuple[ReleasedSource, ...] = Field(repr=False, min_length=1, max_length=2)
    scenes: dict[Identifier, TrialScene]

    @property
    def bundle_hash(self):
        return digest(self.model_dump(mode="json",
                                      exclude={"sources": {index: {"text"} for index in range(len(self.sources))}}))

    @model_validator(mode="after")
    def bound_source_and_scenes(self):
        if self.definition.sources != tuple(source.document for source in self.sources):
            raise ValueError("PDF trial source differs from saved transcript")
        documents = {source.document.id: source.text for source in self.sources}
        excerpts = {item.id: item for item in self.definition.excerpts}
        if any(documents.get(item.document_id) is None or item.text not in documents[item.document_id]
               for item in excerpts.values()):
            raise ValueError("PDF trial excerpt does not match saved transcript")
        locations = {item.id for item in self.definition.entities if item.kind == "location"}
        if set(self.scenes) != locations or any(not scene.first_refs or not set(scene.first_refs) <= excerpts.keys()
                                                 for scene in self.scenes.values()):
            raise ValueError("PDF trial scene has no matching source")
        return self


class TrialMaterial(Contract):
    title: str
    description: str
    refs: tuple[Identifier, ...] = Field(min_length=1)
    map_text: str | None = None


class PDFRoomTrialBundle(PDFTrialBundle):
    kind: Literal["pdf_room_playtest"] = "pdf_room_playtest"
    materials: dict[Identifier, TrialMaterial]
    room_directory: dict[Identifier, tuple[Identifier, ...]]
    phase_directory: dict[Identifier, tuple[Identifier, ...]]
    public_rooms: dict[Identifier, tuple[Identifier, ...]] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def serialize_room_trial(self, handler):
        result = handler(self)
        if not self.public_rooms:
            result.pop("public_rooms", None)
        return result

    @model_validator(mode="after")
    def bound_material_directories(self):
        refs = {excerpt.id for excerpt in self.definition.excerpts}
        if (set(self.room_directory) != set(self.scenes)
                or set(self.phase_directory) != {phase.id for phase in self.definition.phases}
                or not set(self.public_rooms) <= self.phase_directory.keys()
                or any(not set(ids) <= self.scenes.keys() for ids in self.public_rooms.values())
                or any(not set(material.refs) <= refs for material in self.materials.values())
                or any(not set(ids) <= self.materials.keys()
                       for ids in (*self.room_directory.values(), *self.phase_directory.values()))):
            raise ValueError("PDF trial material directory does not match the bound room, phase or sources")
        return self

    def directory(self, room_id, phase_id):
        first = set(self.scenes[room_id].first_refs)
        return {key: self.materials[key] for key in dict.fromkeys(
                (*self.phase_directory[phase_id], *self.room_directory[room_id]))
                if not set(self.materials[key].refs) <= first}

    def lookup_directory(self, room_id, phase_id):
        directory = self.directory(room_id, phase_id)
        destination_refs = {ref for room in self.public_rooms.get(phase_id, ()) if room != room_id
                            for ref in self.scenes[room].first_refs}
        if not destination_refs:
            return directory
        first = set(self.scenes[room_id].first_refs)
        directory.update({key: material for key, material in self.materials.items()
                          if set(material.refs) <= destination_refs and not set(material.refs) <= first})
        return directory


class SceneTrialBundle(Contract):
    """Source-bound scene draft for explicitly approved isolated playtests."""
    kind: Literal["scene_playtest"] = "scene_playtest"
    pdf_sha256: Digest
    decomposition_sha256: Digest
    definition: SceneScenarioPackage
    sources: tuple[ReleasedSource, ...] = Field(repr=False, min_length=1, max_length=2)

    @property
    def bundle_hash(self):
        return digest(self.model_dump(mode="json",
                                      exclude={"sources": {index: {"text"} for index in range(len(self.sources))}}))

    @property
    def scenes(self):
        from .session_copy import SceneBundleView
        return SceneBundleView(self,self.definition).scenes

    @model_validator(mode="after")
    def bound_source(self):
        if self.definition.sources != tuple(source.document for source in self.sources):
            raise ValueError("scene trial does not match its saved transcript")
        documents = {source.document.id: source.text for source in self.sources}
        if any(documents.get(item.document_id) is None or item.text not in documents[item.document_id]
               for item in self.definition.excerpts):
            raise ValueError("scene trial does not match its saved transcript")
        return self


class ScenarioRelease(Contract):
    release_id: RecordID
    imported_by_user_id: RecordID
    published_at: Version
    bundle_hash: Digest
    bundle: ConfirmedScenario = Field(repr=False)

    @property
    def scope(self):
        return self.bundle.confirmation.scope

    @model_validator(mode="after")
    def intact_release(self):
        if self.bundle_hash != self.bundle.bundle_hash:
            raise ValueError("saved release integrity check failed")
        return self


class ScenarioSummary(Contract):
    scenario_id: Identifier
    version: RecordID
    title: str
    scope: Literal["slice", "full_scenario", "trial"]
    release_id: RecordID
    published_at: Version


class CreateSessionRequest(Contract):
    request_id: RecordID
    scenario_id: Identifier
    scenario_version: RecordID
    rules_version: Literal["coc7-basic-1"] = "coc7-basic-1"


class SessionBinding(Contract):
    session_id: RecordID
    owner_user_id: RecordID
    request_id: RecordID
    request_hash: Digest
    release_id: RecordID
    bundle_hash: Digest
    scenario_id: Identifier
    scenario_version: RecordID
    rules_version: Literal["coc7-basic-1"]


class ScenarioConflict(RuntimeError):
    pass


class Releases(Protocol):
    def now(self) -> int: ...
    def add(self, release: ScenarioRelease) -> None: ...
    def get(self, owner: str, scenario_id: str, version: str) -> ScenarioRelease | None: ...
    def by_id(self, release_id: str) -> ScenarioRelease | None: ...
    def list(self, owner: str, *, limit: int=100) -> tuple[ScenarioRelease, ...]: ...


class SessionBindings(Protocol):
    def add(self, binding: SessionBinding) -> None: ...
    def get(self, session_id: str) -> SessionBinding | None: ...
    def by_request(self, owner: str, request_id: str) -> SessionBinding | None: ...


class ReleaseUnitOfWork(AccessUnitOfWork, Protocol):
    releases: Releases
    session_bindings: SessionBindings
