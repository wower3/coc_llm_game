"""Account-private editing and explicit human confirmation, outside all game rooms."""

from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from pydantic import ValidationError

from src_test.domain.game.access import AccessDenied
from src_test.domain.scenario.authoring import (
    AuthoringDraft, AuthoringReceipt, ConfirmDraftRequest, DraftConfirmation, DraftDetail,
    DraftMaterial, DraftRevision, DraftView, EditDraftRequest, ForkDraftRequest,
    PreparationDraftRequest, PublishDraftRequest, ReleasedDraftRequest,
)
from src_test.domain.scenario.models import SourceDocument
from src_test.domain.scenario.preparation import PreparedDraft, digest
from src_test.domain.scenario.releases import (
    ConfirmedScenario, HumanConfirmation, ReleasedSource, ScenarioConflict,
)
from .content_service import ContentService
from .scenario_service import ScenarioService


def changed(record,**values):return AuthoringDraft.model_validate({**record.model_dump(),**values})


class AuthoringService:
    def __init__(self,work_factory):self.work_factory=work_factory

    @staticmethod
    def _view(draft):
        return DraftView.model_validate({k:getattr(draft,k) for k in DraftView.model_fields})

    @staticmethod
    def _owned(work,actor,draft_id):
        draft=work.authoring.get(actor.user_id,draft_id)
        if draft is None:raise AccessDenied('access denied')
        return draft

    @staticmethod
    def _material(work,draft):
        revision=work.authoring.revision(draft.draft_id,draft.revision)
        if (revision is None or revision.content_hash!=draft.content_hash
                or (revision.material.draft.package.scenario_id,revision.material.draft.package.version)
                !=(draft.scenario_id,draft.version)):
            raise ScenarioConflict('draft revision integrity differs')
        return revision.material

    @staticmethod
    def _check(draft,body):
        if (draft.state_version!=body.expected_state_version or draft.content_hash!=body.expected_content_hash):
            raise ScenarioConflict('draft state or reviewed content changed')

    @staticmethod
    def _replay(work,actor,request_id,request_hash):
        receipt=work.authoring.receipt(actor.user_id,request_id)
        if receipt is not None and receipt.request_hash!=request_hash:
            raise ScenarioConflict('authoring request id already used for other input')
        return receipt.result if receipt is not None else None

    @classmethod
    def _finish(cls,work,actor,body,request_hash,draft):
        result=cls._view(draft)
        work.authoring.add_receipt(AuthoringReceipt(owner_user_id=actor.user_id,
            request_id=body.request_id,request_hash=request_hash,result=result))
        work.commit()
        return result

    @staticmethod
    def _new_version(material,new_version):
        data=material.model_dump(mode='json')
        if new_version==data['draft']['package']['version']:
            raise ScenarioConflict('new authoring version must differ')
        data['draft']['package']['version']=new_version
        return DraftMaterial.model_validate(data)

    @staticmethod
    def _new(work,actor,material,**provenance):
        package=material.draft.package
        if (work.authoring.by_version(actor.user_id,package.scenario_id,package.version) is not None
                or work.releases.get(actor.user_id,package.scenario_id,package.version) is not None):
            raise ScenarioConflict('scenario version already exists; derive another version')
        now=work.authoring.now()
        draft=AuthoringDraft(draft_id='draft-'+uuid4().hex,owner_user_id=actor.user_id,
            scenario_id=package.scenario_id,version=package.version,title=package.title,
            content_hash=material.content_hash,created_at=now,updated_at=now,**provenance)
        work.authoring.add(draft)
        work.authoring.add_revision(DraftRevision(draft_id=draft.draft_id,revision=0,
            content_hash=draft.content_hash,material=material,edited_by_user_id=actor.user_id,created_at=now))
        return draft

    def create(self,actor,body):
        if not isinstance(body,(PreparationDraftRequest,ReleasedDraftRequest)):
            raise TypeError('validated authoring source request required')
        request_hash=digest({'operation':'create','body':body.model_dump(mode='json')})
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            replay=self._replay(work,actor,body.request_id,request_hash)
            if replay is not None:return replay
            if isinstance(body,PreparationDraftRequest):
                task=ContentService._owned(work,actor,body.preparation_task_id)
                result=work.preparations.result(task.task_id,'draft')
                if (task.status!='awaiting_review' or result is None or task.draft_hash!=body.preparation_draft_hash
                        or result.content_hash!=task.draft_hash or digest(result.payload)!=result.content_hash):
                    raise ScenarioConflict('preparation draft is unavailable or changed')
                prepared=PreparedDraft.model_validate(result.payload)
                sources=tuple(ReleasedSource(document=SourceDocument.model_validate(s.model_dump(exclude={'text'})),
                    text=s.text,file_sha256=sha256(s.text.encode()).hexdigest(),
                    text_sha256=sha256(s.text.encode()).hexdigest()) for s in task.request.sources)
                material=DraftMaterial(draft=prepared,sources=sources)
                draft=self._new(work,actor,material,preparation_task_id=task.task_id)
            else:
                release=work.releases.by_id(body.release_id)
                if release is None or release.imported_by_user_id!=actor.user_id:raise AccessDenied('access denied')
                material=DraftMaterial(draft=PreparedDraft(package=release.bundle.definition,review_issues=(),
                    source_hashes={s.document.id:s.text_sha256 for s in release.bundle.sources}),sources=release.bundle.sources)
                draft=self._new(work,actor,self._new_version(material,body.new_version),parent_release_id=release.release_id)
            return self._finish(work,actor,body,request_hash,draft)

    def list(self,actor,*,after_id='',limit=50):
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            return tuple(self._view(d) for d in work.authoring.list(actor.user_id,after_id=after_id,limit=limit))

    def get(self,actor,draft_id,*,revision=None):
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            draft=self._owned(work,actor,draft_id)
            if revision is None:
                material=self._material(work,draft)
                stored=work.authoring.confirmation(draft.confirmation_id) if draft.confirmation_id else None
                if draft.confirmation_id and (stored is None or (stored.draft_id,stored.revision,stored.content_hash)
                        !=(draft_id,draft.revision,draft.content_hash)):
                    raise ScenarioConflict('saved confirmation differs from current draft')
                return DraftDetail(view=self._view(draft),material=material,
                    confirmation=stored.confirmation if stored is not None else None)
            result=work.authoring.revision(draft_id,revision)
            if result is None:raise ScenarioConflict('draft revision is unavailable')
            return result

    def revisions(self,actor,draft_id,*,after_revision=-1,limit=50):
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            self._owned(work,actor,draft_id)
            return tuple({'revision':r.revision,'content_hash':r.content_hash,'created_at':r.created_at}
                for r in work.authoring.revisions(draft_id,after_revision=after_revision,limit=limit))

    def confirmations(self,actor,draft_id,*,after_id='',limit=50):
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            self._owned(work,actor,draft_id)
            return work.authoring.confirmations(draft_id,after_id=after_id,limit=limit)

    def _mutate(self,actor,draft_id,body,kind,apply):
        request_hash=digest({'operation':kind,'draft_id':draft_id,'body':body.model_dump(mode='json')})
        with self.work_factory() as work:
            ScenarioService.account(work,actor,exclusive=True)
            replay=self._replay(work,actor,body.request_id,request_hash)
            if replay is not None:return replay
            draft=self._owned(work,actor,draft_id)
            self._check(draft,body)
            result=apply(work,draft)
            return self._finish(work,actor,body,request_hash,result)

    def edit(self,actor,draft_id,body:EditDraftRequest):
        def apply(work,draft):
            if draft.status=='published':raise ScenarioConflict('published draft is immutable')
            if (body.package.scenario_id,body.package.version)!=(draft.scenario_id,draft.version):
                raise ScenarioConflict('use derivation to change scenario version')
            data=self._material(work,draft).model_dump(mode='json')
            data['draft']['package']=body.package.model_dump(mode='json')
            try:material=DraftMaterial.model_validate(data)
            except ValidationError:raise ScenarioConflict('edited draft does not match source snapshots') from None
            now=work.authoring.now()
            updated=changed(draft,state_version=draft.state_version+1,revision=draft.revision+1,
                content_hash=material.content_hash,title=body.package.title,status='draft',
                confirmation_id=None,release_id=None,updated_at=now)
            work.authoring.add_revision(DraftRevision(draft_id=draft_id,revision=updated.revision,
                content_hash=updated.content_hash,material=material,edited_by_user_id=actor.user_id,created_at=now))
            work.authoring.save(updated,expected_state_version=draft.state_version)
            return updated
        return self._mutate(actor,draft_id,body,'edit',apply)

    def confirm(self,actor,draft_id,body:ConfirmDraftRequest):
        def apply(work,draft):
            if draft.status!='draft':raise ScenarioConflict('only an unconfirmed draft can be confirmed')
            material=self._material(work,draft)
            package=material.draft.package
            now=work.authoring.now();key='confirmation-'+uuid4().hex
            confirmation=HumanConfirmation(confirmation_id=key,scenario_id=draft.scenario_id,version=draft.version,
                package_content_sha256=digest(package.model_dump(mode='json')),
                package_file_sha256=digest(package.model_dump(mode='json')),
                source_files=tuple({'id':s.document.id,'path':s.document.path,'file_sha256':s.file_sha256,
                    'text_sha256':s.text_sha256} for s in material.sources),scope=body.scope,
                reviewer_reference=actor.user_id,confirmed_on=datetime.fromtimestamp(now,timezone.utc).date().isoformat(),
                evidence={'kind':'authenticated_review','text':body.review_statement,
                    'context':'Explicit owner review of the exact authoring revision and material hash.',
                    'review_request_reference':body.request_id},human_confirmed=True)
            work.authoring.add_confirmation(DraftConfirmation(confirmation_id=key,draft_id=draft_id,
                revision=draft.revision,content_hash=draft.content_hash,confirmed_at=now,confirmation=confirmation))
            updated=changed(draft,state_version=draft.state_version+1,status='confirmed',confirmation_id=key,updated_at=now)
            work.authoring.save(updated,expected_state_version=draft.state_version)
            return updated
        return self._mutate(actor,draft_id,body,'confirm',apply)

    def publish(self,actor,draft_id,body:PublishDraftRequest):
        def apply(work,draft):
            if draft.status!='confirmed' or draft.confirmation_id!=body.confirmation_id:
                raise ScenarioConflict('current exact confirmation is required')
            saved=work.authoring.confirmation(body.confirmation_id)
            if saved is None or (saved.draft_id,saved.revision,saved.content_hash)!=(draft_id,draft.revision,draft.content_hash):
                raise ScenarioConflict('confirmation no longer matches the draft')
            material=self._material(work,draft)
            bundle=ConfirmedScenario(definition=material.draft.package,confirmation=saved.confirmation,sources=material.sources)
            release=ScenarioService.import_confirmed_in(work,actor,bundle)
            updated=changed(draft,state_version=draft.state_version+1,status='published',release_id=release.release_id,
                updated_at=work.authoring.now())
            work.authoring.save(updated,expected_state_version=draft.state_version)
            return updated
        return self._mutate(actor,draft_id,body,'publish',apply)

    def fork(self,actor,draft_id,body:ForkDraftRequest):
        def apply(work,draft):
            return self._new(work,actor,self._new_version(self._material(work,draft),body.new_version),
                parent_draft_id=draft_id)
        return self._mutate(actor,draft_id,body,'fork',apply)
