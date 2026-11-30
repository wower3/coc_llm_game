from copy import deepcopy
import unittest
from unittest.mock import patch

from src_test.domain.game.access import AccessDenied, Account, Principal
from src_test.domain.scenario.authoring import (
    ConfirmDraftRequest, EditDraftRequest, ForkDraftRequest, PublishDraftRequest, ReleasedDraftRequest,
)
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.releases import CreateSessionRequest, ScenarioConflict
from src_test.service.authoring_service import AuthoringService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.authoring_fixtures import mutation, prepared_draft
from tests.fakes_authoring import MemoryAuthoring
from tests.fakes_runtime import MemoryDatabase
from tests.release_fixtures import confirmed_bundle


class AuthoringTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.owner,self.other=Principal(user_id='author'),Principal(user_id='other')
        with self.db.work() as work:
            for user in (self.owner,self.other):
                work.accounts.add(Account(user_id=user.user_id,login=user.user_id,password_hash='test-only'))
            work.commit()
        self.request=prepared_draft(self.db.work,self.owner)
        self.service=AuthoringService(self.db.work)
        self.view=self.service.create(self.owner,self.request)

    def edit_request(self,view=None,*,key='edit',title='修订的协议样例'):
        view=view or self.view
        package=self.service.get(self.owner,view.draft_id).material.draft.package.model_dump(mode='json')
        package['title']=title
        return EditDraftRequest(**mutation(view,key,package=package))

    def confirmation(self,view=None,*,key='confirm'):
        view=view or self.view
        return ConfirmDraftRequest(**mutation(view,key,scope='slice',review_statement='仅为程序验证而显式提交审核动作。'))

    def confirmed(self,view=None,*,key='confirm'):
        view=view or self.view
        return self.service.confirm(self.owner,view.draft_id,self.confirmation(view,key=key))

    def publish(self,view):
        body=PublishDraftRequest(**mutation(view,'publish-'+view.version,confirmation_id=view.confirmation_id))
        return self.service.publish(self.owner,view.draft_id,body),body

    def test_copy_keeps_preparation_and_game_state_unchanged_and_is_idempotent(self):
        before=deepcopy(self.db.data)
        self.assertEqual(self.service.create(self.owner,self.request),self.view)
        self.assertEqual(before,self.db.data)
        detail=self.service.get(self.owner,self.view.draft_id)
        self.assertEqual(detail.material.draft.package.status,'draft')
        self.assertTrue(detail.material.draft.analysis_notes)
        self.assertIsNone(detail.confirmation)
        self.assertFalse(self.db.data['sessions'])
        self.assertFalse(self.db.data['events'])
        self.assertFalse(self.db.data['releases'])

    def test_ownership_is_checked_on_every_read_and_mutation(self):
        for operation in (
            lambda:self.service.get(self.other,self.view.draft_id),
            lambda:self.service.get(self.other,self.view.draft_id,revision=0),
            lambda:self.service.revisions(self.other,self.view.draft_id),
            lambda:self.service.edit(self.other,self.view.draft_id,self.edit_request()),
            lambda:self.service.confirm(self.other,self.view.draft_id,self.confirmation()),
            lambda:self.service.publish(self.other,self.view.draft_id,PublishDraftRequest(**mutation(self.view,'pub',confirmation_id='forged'))),
            lambda:self.service.fork(self.other,self.view.draft_id,ForkDraftRequest(**mutation(self.view,'fork',new_version='other-version'))),
            lambda:self.service.create(self.other,self.request),
        ):
            with self.assertRaises(AccessDenied):operation()
        self.assertEqual(self.service.list(self.other),())

    def test_wrong_preparation_hash_and_duplicate_version_are_rejected(self):
        for body in (self.request.model_copy(update={'request_id':'another','preparation_draft_hash':'0'*64}),
                     self.request.model_copy(update={'request_id':'another'})):
            with self.assertRaises(ScenarioConflict):self.service.create(self.owner,body)
        self.assertEqual(len(self.db.data['scenario_drafts']),1)

    def test_edit_validates_exact_quotes_source_set_and_version_identity(self):
        original=self.edit_request().model_dump(mode='json')
        for part in ('quote','source','identity'):
            body=deepcopy(original)
            if part=='quote':body['package']['excerpts'][0]['text']='原文中并不存在的引文。'
            elif part=='source':body['package']['sources'][0]['path']='other.txt'
            else:body['package']['version']='replacement-version'
            with self.assertRaises(ScenarioConflict):
                self.service.edit(self.owner,self.view.draft_id,EditDraftRequest.model_validate(body))
        self.assertEqual(self.service.get(self.owner,self.view.draft_id).view,self.view)

    def test_confirmation_binds_server_identity_and_exact_material(self):
        view=self.confirmed()
        detail=self.service.get(self.owner,view.draft_id)
        self.assertEqual(detail.confirmation.reviewer_reference,self.owner.user_id)
        self.assertEqual(detail.confirmation.evidence.kind,'authenticated_review')
        self.assertEqual(detail.confirmation.scope,'slice')
        saved=self.db.data['scenario_draft_confirmations'][view.confirmation_id]
        self.assertEqual((saved.revision,saved.content_hash),(self.view.revision,self.view.content_hash))
        self.assertFalse(self.db.data['releases'])

    def test_large_UTF8_edit_is_rejected_before_a_revision_is_saved(self):
        data=self.edit_request().model_dump(mode='json')
        data['package']['background']='汉'*600000
        before=deepcopy(self.db.data)
        with self.assertRaises(ScenarioConflict):
            self.service.edit(self.owner,self.view.draft_id,EditDraftRequest.model_validate(data))
        self.assertEqual(before,self.db.data)

    def test_edit_clears_confirmation_even_for_identical_content_and_old_replay_cannot_restore_it(self):
        confirm_request=self.confirmation()
        confirmed=self.confirmed()
        package=self.service.get(self.owner,self.view.draft_id).material.draft.package
        edit=EditDraftRequest(**mutation(confirmed,'edit-same',package=package))
        edited=self.service.edit(self.owner,self.view.draft_id,edit)
        self.assertEqual(edited.content_hash,confirmed.content_hash)
        self.assertEqual((edited.status,edited.confirmation_id,edited.revision),('draft',None,1))
        self.assertEqual(self.service.confirm(self.owner,self.view.draft_id,confirm_request),confirmed)
        self.assertEqual(self.service.get(self.owner,self.view.draft_id).view,edited)
        with self.assertRaises(ScenarioConflict):
            self.service.publish(self.owner,self.view.draft_id,PublishDraftRequest(**mutation(edited,'old-pub',confirmation_id=confirmed.confirmation_id)))
        self.assertIn(confirmed.confirmation_id,self.db.data['scenario_draft_confirmations'])

    def test_no_confirmation_or_changed_hash_cannot_publish(self):
        for view,confirmation in ((self.view,'invented'),(self.confirmed(), 'wrong-confirmation')):
            with self.assertRaises(ScenarioConflict):
                self.service.publish(self.owner,view.draft_id,PublishDraftRequest(**mutation(view,'publish-rejected',confirmation_id=confirmation)))
        confirmed=self.service.get(self.owner,self.view.draft_id).view
        body=PublishDraftRequest(**mutation(confirmed,'pub-hash',confirmation_id=confirmed.confirmation_id))
        with self.assertRaises(ScenarioConflict):
            self.service.publish(self.owner,self.view.draft_id,body.model_copy(update={'expected_content_hash':'0'*64}))
        self.assertFalse(self.db.data['releases'])

    def test_all_successful_mutations_replay_without_changing_state(self):
        edit=self.edit_request()
        edited=self.service.edit(self.owner,self.view.draft_id,edit)
        self.assertEqual(self.service.edit(self.owner,self.view.draft_id,edit),edited)
        confirmation=self.confirmation(edited)
        confirmed=self.service.confirm(self.owner,self.view.draft_id,confirmation)
        self.assertEqual(self.service.confirm(self.owner,self.view.draft_id,confirmation),confirmed)
        published,publish_body=self.publish(confirmed)
        before=deepcopy(self.db.data)
        self.assertEqual(self.service.publish(self.owner,published.draft_id,publish_body),published)
        self.assertEqual(self.service.edit(self.owner,published.draft_id,edit),edited)
        self.assertEqual(before,self.db.data)
        self.assertEqual(len(self.db.data['releases']),1)

    def test_request_id_cannot_be_reused_for_changed_content_or_a_different_operation(self):
        request=self.edit_request()
        self.service.edit(self.owner,self.view.draft_id,request)
        changed=request.model_dump(mode='json');changed['package']['title']='不同请求'
        with self.assertRaises(ScenarioConflict):
            self.service.edit(self.owner,self.view.draft_id,EditDraftRequest.model_validate(changed))
        with self.assertRaises(ScenarioConflict):
            self.service.confirm(self.owner,self.view.draft_id,self.confirmation(key=self.request.request_id))

    def test_stale_edit_and_hash_lose_without_partial_revision(self):
        self.service.edit(self.owner,self.view.draft_id,self.edit_request(key='first'))
        with self.assertRaises(ScenarioConflict):
            self.service.edit(self.owner,self.view.draft_id,self.edit_request(key='second'))
        self.assertEqual(len(self.db.data['scenario_draft_revisions']),2)

    def test_publish_and_derive_do_not_upgrade_existing_room_or_inherit_confirmation(self):
        published,_=self.publish(self.confirmed())
        rooms=SessionService(self.db.work)
        room=rooms.create_from_release(self.owner,CreateSessionRequest(request_id='room',
            scenario_id=published.scenario_id,scenario_version=published.version))
        fork=ForkDraftRequest(**mutation(published,'fork',new_version='new-version'))
        derived=self.service.fork(self.owner,published.draft_id,fork)
        self.assertEqual(self.service.fork(self.owner,published.draft_id,fork),derived)
        self.assertEqual((derived.status,derived.confirmation_id),('draft',None))
        newer,_=self.publish(self.confirmed(derived,key='confirm-new'))
        self.assertNotEqual(published.release_id,newer.release_id)
        self.assertEqual(rooms.scenario(self.owner,room.session_id).release_id,published.release_id)
        with self.assertRaises(ScenarioConflict):
            self.service.edit(self.owner,published.draft_id,self.edit_request(published,key='new-edit'))

    def test_owned_maintenance_release_can_seed_new_unconfirmed_version(self):
        original=ScenarioService(self.db.work).import_confirmed(self.owner,confirmed_bundle())
        body=ReleasedDraftRequest(source_kind='release',request_id='from-release',release_id=original.release_id,new_version='derived-1')
        draft=self.service.create(self.owner,body)
        self.assertEqual((draft.status,draft.confirmation_id),('draft',None))
        self.assertIsNone(self.service.get(self.owner,draft.draft_id).confirmation)
        with self.assertRaises(AccessDenied):self.service.create(self.other,body)
        with self.assertRaises(ScenarioConflict):
            self.service.create(self.owner,body.model_copy(update={'request_id':'same-version','new_version':original.version}))

    def test_failed_publish_rolls_back_release_head_and_request_receipt_together(self):
        confirmed=self.confirmed()
        before=deepcopy(self.db.data)
        with patch.object(MemoryAuthoring,'save',side_effect=RuntimeError('explicit save failure')):
            with self.assertRaises(RuntimeError):self.publish(confirmed)
        self.assertEqual(before,self.db.data)
        self.assertEqual(self.publish(confirmed)[0].status,'published')

    def test_revision_history_is_immutable_and_paged_without_world_writes(self):
        edited=self.service.edit(self.owner,self.view.draft_id,self.edit_request())
        first=self.service.get(self.owner,self.view.draft_id,revision=0)
        self.assertEqual(first.material.draft.package.title,self.view.title)
        self.assertEqual([r['revision'] for r in self.service.revisions(self.owner,self.view.draft_id,limit=1)],[0])
        self.assertEqual([r['revision'] for r in self.service.revisions(self.owner,self.view.draft_id,after_revision=0)],[1])
        self.assertEqual(self.service.list(self.owner,limit=1),(edited,))
        self.assertFalse(self.db.data['events'])

    def test_deactivated_owner_cannot_replay_prior_success_or_read_material(self):
        with self.db.work() as work:
            account=work.data['accounts'][self.owner.user_id]
            work.data['accounts'][self.owner.user_id]=account.model_copy(update={'active':False})
            work.commit()
        with self.assertRaises(AccessDenied):self.service.create(self.owner,self.request)
        with self.assertRaises(AccessDenied):self.service.get(self.owner,self.view.draft_id)


if __name__=='__main__':unittest.main()
