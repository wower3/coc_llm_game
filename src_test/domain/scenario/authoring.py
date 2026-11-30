"""Private authoring snapshots; human review never comes from a model flag."""

from typing import Annotated, Literal, Protocol

from pydantic import Field, StringConstraints, model_validator

from src_test.domain.game.contracts import Contract, RecordID, Version
from .models import Identifier, ScenarioPackage, AnyScenarioPackage
from .preparation import Digest, PreparedDraft, digest
from .releases import HumanConfirmation, ReleasedSource

AuthoringVersion = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=128)]


class PreparationDraftRequest(Contract):
    source_kind: Literal['preparation']
    request_id: RecordID
    preparation_task_id: RecordID
    preparation_draft_hash: Digest


class ReleasedDraftRequest(Contract):
    source_kind: Literal['release']
    request_id: RecordID
    release_id: RecordID
    new_version: AuthoringVersion


CreateDraftRequest = Annotated[PreparationDraftRequest | ReleasedDraftRequest, Field(discriminator='source_kind')]


class DraftMutation(Contract):
    request_id: RecordID
    expected_state_version: Version
    expected_content_hash: Digest


class EditDraftRequest(DraftMutation):
    package: AnyScenarioPackage


class ConfirmDraftRequest(DraftMutation):
    scope: Literal['slice','full_scenario']
    review_statement: Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=4000)]


class PublishDraftRequest(DraftMutation):
    confirmation_id: RecordID


class ForkDraftRequest(DraftMutation):
    new_version: AuthoringVersion


class DraftMaterial(Contract):
    draft: PreparedDraft
    sources: Annotated[tuple[ReleasedSource,...],Field(min_length=1,max_length=20,repr=False)]

    @property
    def content_hash(self):return digest(self.model_dump(mode='json'))

    @model_validator(mode='after')
    def source_integrity(self):
        package=self.draft.package
        snapshots={s.document.id:s for s in self.sources}
        if len(snapshots)!=len(self.sources) or set(snapshots)!={s.id for s in package.sources}:
            raise ValueError('draft source set differs')
        if sum(len(s.text) for s in self.sources)>400000:
            raise ValueError('authoring source limit exceeded')
        if len(package.title)>256 or len(package.version)>128:
            raise ValueError('authoring metadata limit exceeded')
        for source in package.sources:
            snapshot=snapshots[source.id]
            if (snapshot.document!=source or self.draft.source_hashes.get(source.id)!=snapshot.text_sha256):
                raise ValueError('draft source identity or hash differs')
        if set(self.draft.source_hashes)!=set(snapshots):raise ValueError('unexpected source hash')
        for excerpt in package.excerpts:
            if excerpt.text not in snapshots[excerpt.document_id].text:
                raise ValueError('draft excerpt is not an exact source quote')
        if len(self.model_dump_json().encode('utf-8'))>1500000:raise ValueError('authoring material limit exceeded')
        return self


class DraftRevision(Contract):
    draft_id: RecordID
    revision: Version
    content_hash: Digest
    material: DraftMaterial = Field(repr=False)
    edited_by_user_id: RecordID
    created_at: Version

    @model_validator(mode='after')
    def intact(self):
        if self.content_hash!=self.material.content_hash:raise ValueError('draft revision hash differs')
        return self


class AuthoringDraft(Contract):
    draft_id: RecordID
    owner_user_id: RecordID
    scenario_id: Identifier
    version: Annotated[str,Field(min_length=1,max_length=128)]
    title: Annotated[str,Field(min_length=1,max_length=256)]
    state_version: Version = 0
    revision: Version = 0
    content_hash: Digest
    status: Literal['draft','confirmed','published'] = 'draft'
    preparation_task_id: RecordID | None = None
    parent_draft_id: RecordID | None = None
    parent_release_id: RecordID | None = None
    confirmation_id: RecordID | None = None
    release_id: RecordID | None = None
    created_at: Version
    updated_at: Version

    @model_validator(mode='after')
    def lifecycle(self):
        if (self.confirmation_id is not None)!=(self.status in ('confirmed','published')):
            raise ValueError('confirmation and authoring lifecycle differ')
        if (self.release_id is not None)!=(self.status=='published'):
            raise ValueError('release and authoring lifecycle differ')
        if self.revision>self.state_version:raise ValueError('content revision exceeds state version')
        return self


class DraftView(Contract):
    draft_id: RecordID
    scenario_id: Identifier
    version: str
    title: str
    state_version: Version
    revision: Version
    content_hash: Digest
    status: Literal['draft','confirmed','published']
    confirmation_id: RecordID | None
    release_id: RecordID | None


class DraftDetail(Contract):
    view: DraftView
    material: DraftMaterial = Field(repr=False)
    confirmation: HumanConfirmation | None = None


class DraftConfirmation(Contract):
    confirmation_id: RecordID
    draft_id: RecordID
    revision: Version
    content_hash: Digest
    confirmed_at: Version
    confirmation: HumanConfirmation

    @model_validator(mode='after')
    def intact(self):
        if self.confirmation_id!=self.confirmation.confirmation_id:
            raise ValueError('confirmation identity differs')
        return self


class AuthoringReceipt(Contract):
    owner_user_id: RecordID
    request_id: RecordID
    request_hash: Digest
    result: DraftView


class AuthoringRepository(Protocol):
    def now(self)->int:...
    def add(self,draft:AuthoringDraft)->None:...
    def get(self,owner:str,draft_id:str)->AuthoringDraft | None:...
    def by_version(self,owner:str,scenario_id:str,version:str)->AuthoringDraft | None:...
    def save(self,draft:AuthoringDraft,*,expected_state_version:int)->None:...
    def list(self,owner:str,*,after_id:str='',limit:int=50)->tuple[AuthoringDraft,...]:...
    def add_revision(self,revision:DraftRevision)->None:...
    def revision(self,draft_id:str,revision:int)->DraftRevision | None:...
    def revisions(self,draft_id:str,*,after_revision:int=-1,limit:int=50)->tuple[DraftRevision,...]:...
    def add_confirmation(self,confirmation:DraftConfirmation)->None:...
    def confirmation(self,confirmation_id:str)->DraftConfirmation | None:...
    def confirmations(self,draft_id:str,*,after_id:str='',limit:int=50)->tuple[DraftConfirmation,...]:...
    def receipt(self,owner:str,request_id:str)->AuthoringReceipt | None:...
    def add_receipt(self,receipt:AuthoringReceipt)->None:...
