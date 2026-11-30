import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.scenario_service import ScenarioService
from src_test.service.session_service import SessionService
from tests.fakes_runtime import MemoryDatabase
from tests.release_fixtures import confirmed_bundle


class ScenarioAPITests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.auth=AuthService(self.db.work,ScryptPasswords())
        self.password="scenario-api-test-password"
        self.owner=self.auth.provision("scenario-owner",self.password)
        self.member=self.auth.provision("scenario-member",self.password)
        self.outsider=self.auth.provision("scenario-outsider",self.password)
        self.scenarios=ScenarioService(self.db.work)
        self.rooms=SessionService(self.db.work)
        self.scenarios.import_confirmed(self.owner,confirmed_bundle())
        self.client=TestClient(create_runtime_app(auth_service=self.auth,session_service=self.rooms,
            scenario_service=self.scenarios),raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.owner_headers=self.headers("scenario-owner")
        self.body={"request_id":"room-request-1","scenario_id":"release_protocol","scenario_version":"test-1"}

    def headers(self,login):
        return {"Authorization":"Bearer "+self.auth.login(login,self.password).access_token}

    def create(self):
        result=self.client.post("/sessions",headers=self.owner_headers,json=self.body)
        self.assertEqual(result.status_code,201)
        return result.json()

    def test_catalog_and_bound_metadata_only_expose_safe_fields(self):
        result=self.client.get("/scenarios",headers=self.owner_headers)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()[0]["scope"],"slice")
        self.assertEqual(result.headers["cache-control"],"no-store")
        for private in ("test-only-private-keeper-material","失踪事件","definition","source_files","confirmation","bundle_hash"):
            self.assertNotIn(private,result.text)
        room=self.create()
        self.assertEqual(self.client.get("/sessions/"+room["session_id"]+"/scenario",headers=self.owner_headers).json(),result.json()[0])

    def test_room_creation_authentication_and_idempotence(self):
        self.assertEqual(self.client.post("/sessions",json=self.body).status_code,401)
        room=self.create()
        self.assertEqual(self.create(),room)
        self.assertEqual(len(self.db.data["sessions"]),1)
        changed={**self.body,"scenario_version":"test-2"}
        self.assertEqual(self.client.post("/sessions",headers=self.owner_headers,json=changed).status_code,409)

    def test_draft_flags_and_actor_or_room_ids_cannot_authorize_creation(self):
        for extra in ({"published":True},{"human_confirmed":True},{"owner_user_id":self.owner.user_id},
                      {"session_id":"chosen-room"},{"rules_version":"model-chosen-rules"}):
            response=self.client.post("/sessions",headers=self.owner_headers,json={**self.body,**extra})
            self.assertEqual(response.status_code,422)
            self.assertEqual(response.json(),{"error":"invalid_request"})
        missing={**self.body,"scenario_version":"unconfirmed-draft"}
        self.assertEqual(self.client.post("/sessions",headers=self.owner_headers,json=missing).status_code,403)

    def test_release_is_private_but_current_room_members_can_read_bound_summary(self):
        member=self.headers("scenario-member")
        self.assertEqual(self.client.get("/scenarios",headers=member).json(),[])
        self.assertEqual(self.client.post("/sessions",headers=member,json=self.body).status_code,403)
        room=self.create()
        self.rooms.add_member(self.owner,room["session_id"],self.member.user_id)
        path="/sessions/"+room["session_id"]+"/scenario"
        self.assertEqual(self.client.get(path,headers=member).status_code,200)
        self.assertEqual(self.client.get(path,headers=self.headers("scenario-outsider")).status_code,403)
        self.rooms.remove_member(self.owner,room["session_id"],self.member.user_id)
        self.assertEqual(self.client.get(path,headers=member).status_code,403)

    def test_client_cannot_publish_with_arbitrary_approval_json(self):
        for path in ("/scenarios","/scenarios/release_protocol/versions/test-1/publish"):
            result=self.client.post(path,headers=self.owner_headers,json={"human_confirmed":True})
            self.assertIn(result.status_code,(404,405))


if __name__=="__main__":unittest.main()
