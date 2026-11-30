import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.content_service import ContentService, PreparationExecutor
from tests.fakes_runtime import MemoryDatabase
from tests.preparation_fixtures import FakePreparationModel, profile, request


class PreparationAPITests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.auth = AuthService(self.db.work, ScryptPasswords())
        self.owner = self.auth.provision("preparer", "test-preparation-password")
        self.other = self.auth.provision("another", "test-preparation-password")
        self.content = ContentService(self.db.work, profile())
        self.client = TestClient(create_runtime_app(auth_service=self.auth, content_service=self.content),
            raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.headers = self.headers_for("preparer")

    def headers_for(self, login):
        return {"Authorization": "Bearer " + self.auth.login(login, "test-preparation-password").access_token}

    def create(self):
        response = self.client.post("/preparations", headers=self.headers, json=request().model_dump(mode="json"))
        self.assertEqual(response.status_code, 202)
        return response.json()

    def test_authenticated_create_status_and_idempotence_have_no_source_or_lease_leak(self):
        body = request().model_dump(mode="json")
        self.assertEqual(self.client.post("/preparations", json=body).status_code, 401)
        first = self.create()
        self.assertEqual(self.create(), first)
        result = self.client.get("/preparations/"+first["task_id"], headers=self.headers)
        self.assertEqual(result.json(), first)
        self.assertEqual(result.headers["cache-control"], "no-store")
        for field in ("lease_id", "worker_id", "configuration_hash", "村民"):
            self.assertNotIn(field, result.text)

    def test_private_catalog_has_titles_and_paging_but_no_sources_or_worker_material(self):
        first=self.create()
        response=self.client.get('/preparations?limit=1',headers=self.headers)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()[0]['task_id'],first['task_id'])
        self.assertTrue(response.json()[0]['title'])
        for field in ('sources','text','lease_id','worker_id','configuration_hash'):
            self.assertNotIn('"'+field+'"',response.text)
        self.assertEqual(self.client.get('/preparations',headers=self.headers_for('another')).json(),[])
        self.assertEqual(self.client.get('/preparations').status_code,401)
        self.assertEqual(self.client.get('/preparations?limit=1001',headers=self.headers).status_code,422)

    def test_other_account_cannot_read_sources_or_draft_cancel_or_retry(self):
        view = self.create()
        base = "/preparations/"+view["task_id"]
        other = self.headers_for("another")
        for suffix in ("", "/sources", "/draft"):
            response = self.client.get(base+suffix, headers=other)
            self.assertEqual((response.status_code, response.json()), (403, {"error":"access_denied"}))
        for suffix in ("cancel", "retry"):
            self.assertEqual(self.client.post(base+"/"+suffix, headers=other, json={"expected_revision":0}).status_code, 403)

    def test_source_paths_actor_and_publication_fields_cannot_be_injected(self):
        for extra in ({"owner_user_id": self.other.user_id}, {"status":"published"}):
            result = self.client.post("/preparations", headers=self.headers, json={**request().model_dump(), **extra})
            self.assertEqual(result.status_code, 422)
            self.assertEqual(result.json(), {"error":"invalid_request"})
        body = request().model_dump()
        body["sources"][0]["path"] = "../private-credential-file.md"
        result = self.client.post("/preparations", headers=self.headers, json=body)
        self.assertEqual(result.status_code, 422)
        self.assertNotIn("private-credential", result.text)

    def test_owner_reads_only_unconfirmed_draft_and_cancel_has_revision_check(self):
        view = self.create()
        base = "/preparations/"+view["task_id"]
        self.assertEqual(self.client.get(base+"/draft", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.get(base+"/sources", headers=self.headers).json()[0]["text"], request().sources[0].text)
        executor = PreparationExecutor(self.content, FakePreparationModel(self.content.profile))
        executor.run_once(task_id=view["task_id"])
        executor.run_once(task_id=view["task_id"])
        result = self.client.get(base+"/draft", headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["package"]["status"], "draft")
        self.assertFalse(result.json()["human_confirmed"])
        self.assertEqual(self.client.post(base+"/cancel", headers=self.headers, json={"expected_revision":0}).status_code, 409)
        self.assertEqual(self.client.post(base+"/cancel", headers=self.headers,
            json={"expected_revision":True}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
