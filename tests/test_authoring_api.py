import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.domain.scenario.authoring import DraftView
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.authoring_service import AuthoringService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.authoring_fixtures import mutation, prepared_draft
from tests.fakes_runtime import MemoryDatabase


class AuthoringAPITests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase();self.password='authoring-test-password'
        self.auth=AuthService(self.db.work,ScryptPasswords())
        self.owner=self.auth.provision('authoring-owner',self.password)
        self.other=self.auth.provision('authoring-other',self.password)
        self.service=AuthoringService(self.db.work)
        self.body=prepared_draft(self.db.work,self.owner).model_dump(mode='json')
        self.client=TestClient(create_runtime_app(auth_service=self.auth,authoring_service=self.service,
            scenario_service=ScenarioService(self.db.work),session_service=SessionService(self.db.work)),raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers={'Authorization':'Bearer '+self.auth.login('authoring-owner',self.password).access_token}
        self.other_headers={'Authorization':'Bearer '+self.auth.login('authoring-other',self.password).access_token}

    def create(self):
        response=self.client.post('/scenario-drafts',headers=self.headers,json=self.body)
        self.assertEqual(response.status_code,201,response.text)
        return DraftView.model_validate(response.json())

    def test_authentication_private_material_and_safe_catalog(self):
        self.assertEqual(self.client.post('/scenario-drafts',json=self.body).status_code,401)
        view=self.create();path='/scenario-drafts/'+view.draft_id
        detail=self.client.get(path,headers=self.headers)
        self.assertEqual(detail.status_code,200)
        self.assertIn('material',detail.json())
        self.assertEqual(detail.headers['cache-control'],'no-store')
        listing=self.client.get('/scenario-drafts',headers=self.headers)
        self.assertNotIn('material',listing.text)
        self.assertEqual(self.client.get('/scenario-drafts',headers=self.other_headers).json(),[])
        for suffix in ('','/revisions','/revisions/0','/confirmations'):
            self.assertEqual(self.client.get(path+suffix,headers=self.other_headers).status_code,403)
        self.assertEqual(self.client.get('/scenario-drafts/missing',headers=self.other_headers).json(),{'error':'access_denied'})

    def test_edit_confirm_publish_replay_and_room_creation_over_HTTP(self):
        view=self.create();path='/scenario-drafts/'+view.draft_id
        package=self.client.get(path,headers=self.headers).json()['material']['draft']['package']
        package['title']='HTTP 修订后的协议样例'
        edit=mutation(view,'edit',package=package)
        response=self.client.put(path,headers=self.headers,json=edit)
        self.assertEqual(response.status_code,200,response.text)
        edited=DraftView.model_validate(response.json())
        self.assertEqual(self.client.put(path,headers=self.headers,json=edit).json(),edited.model_dump(mode='json'))
        confirm=mutation(edited,'confirm',scope='slice',review_statement='程序协议检查用的显式审核，不代表真实剧本内容批准。')
        response=self.client.post(path+'/confirm',headers=self.headers,json=confirm)
        self.assertEqual(response.status_code,200,response.text)
        confirmed=DraftView.model_validate(response.json())
        publish=mutation(confirmed,'publish',confirmation_id=confirmed.confirmation_id)
        response=self.client.post(path+'/publish',headers=self.headers,json=publish)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.post(path+'/publish',headers=self.headers,json=publish).json(),response.json())
        self.assertEqual(self.client.post('/sessions',headers=self.headers,json={
            'request_id':'open','scenario_id':view.scenario_id,'scenario_version':view.version}).status_code,201)
        public=self.client.get('/scenarios',headers=self.headers).text
        for secret in ('source_files','review_statement','confirmation','definition','material'):
            self.assertNotIn(secret,public)

    def test_arbitrary_approval_identity_sources_and_boolean_versions_are_rejected(self):
        view=self.create();path='/scenario-drafts/'+view.draft_id
        package=self.client.get(path,headers=self.headers).json()['material']['draft']['package']
        for extra in ({'human_confirmed':True},{'owner_user_id':self.other.user_id},{'sources':[]}):
            response=self.client.put(path,headers=self.headers,json=mutation(view,'edit',package=package,**extra))
            self.assertEqual(response.status_code,422)
            self.assertEqual(response.json(),{'error':'invalid_request'})
        for extra in ({'confirmation':{'human_confirmed':True}},{'reviewer_reference':'forged'},
                      {'expected_state_version':True},{'review_statement':'   '}):
            body=mutation(view,'confirm',scope='slice',review_statement='test approval action')
            body.update(extra)
            self.assertEqual(self.client.post(path+'/confirm',headers=self.headers,json=body).status_code,422)

    def test_other_account_cannot_confirm_publish_edit_or_derive(self):
        view=self.create();path='/scenario-drafts/'+view.draft_id
        package=self.service.get(self.owner,view.draft_id).material.draft.package.model_dump(mode='json')
        actions=[('put','',mutation(view,'edit',package=package)),
            ('post','/confirm',mutation(view,'confirm',scope='slice',review_statement='test')),
            ('post','/publish',mutation(view,'publish',confirmation_id='forged')),
            ('post','/fork',mutation(view,'fork',new_version='other'))]
        for method,suffix,body in actions:
            response=getattr(self.client,method)(path+suffix,headers=self.other_headers,json=body)
            self.assertEqual(response.status_code,403)

    def test_stale_confirmation_and_invalid_quote_are_redacted_conflicts(self):
        view=self.create();path='/scenario-drafts/'+view.draft_id
        package=self.service.get(self.owner,view.draft_id).material.draft.package.model_dump(mode='json')
        package['excerpts'][0]['text']='PRIVATE_INVALID_QUOTE'
        response=self.client.put(path,headers=self.headers,json=mutation(view,'bad-edit',package=package))
        self.assertEqual(response.status_code,409)
        self.assertNotIn('PRIVATE_INVALID_QUOTE',response.text)
        response=self.client.post(path+'/confirm',headers=self.headers,json={
            **mutation(view,'stale',scope='slice',review_statement='test'),'expected_content_hash':'0'*64})
        self.assertEqual(response.status_code,409)

    def test_history_paging_and_invalid_numeric_cursors(self):
        view=self.create();path='/scenario-drafts/'+view.draft_id
        self.assertEqual(self.client.get(path+'/revisions?limit=1',headers=self.headers).json()[0]['revision'],0)
        for target in ('/scenario-drafts?limit=1001',path+'/revisions?after_revision=-2',path+'/revisions/-1'):
            self.assertEqual(self.client.get(target,headers=self.headers).status_code,422)
        self.assertIn('/scenario-drafts/{draft_id}/publish',self.client.get('/openapi.json').json()['paths'])


if __name__=='__main__':unittest.main()
