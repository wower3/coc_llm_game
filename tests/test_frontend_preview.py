"""Preview startup must stay separate from real SQL and model factories."""
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts.preview_frontend import account_config, create_preview_app
from src_test.infrastructure.security.passwords import ScryptPasswords


class FrontendPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.account = {"schema_version": "frontend-preview-account-1", "login": "preview-user",
            "password_hash": ScryptPasswords().hash("preview-unit-test-only")}

    def setUp(self):
        self.client = TestClient(create_preview_app(self.account, "http://127.0.0.1:5770"))
        self.addCleanup(self.client.close)

    def auth(self):
        response = self.client.post("/runtime/auth/login", json={"login": "preview-user", "password": "preview-unit-test-only"})
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def test_preview_html_is_marked_and_uses_the_same_origin_without_changing_source(self):
        source = Path("src_test/front/index.html").read_bytes()
        for path in ("/", "/play/", "/play/index.html", "/play/game.html"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("本地前端预览", response.text)
            self.assertIn('value="http://127.0.0.1:5770"', response.text)
            self.assertIn('<option value="memory" selected>', response.text)
            self.assertNotIn(self.account["password_hash"], response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(source, Path("src_test/front/index.html").read_bytes())

    def test_login_feed_ack_and_confirmation_have_no_fault_injection(self):
        headers = self.auth(); base = "/runtime/sessions/room-a"
        self.assertEqual(self.client.get(base).status_code, 401)
        self.assertEqual(self.client.get(base + "/characters", headers=headers).json()[0]["character_id"], "actor-a")
        item = self.client.get(base + "/feed", headers=headers).json()["items"][0]
        self.assertIn("演示记录", item["payload"]["text"])
        self.assertEqual(self.client.post(base + "/feed/" + item["message_id"] + "/ack", headers=headers,
            json={"receipt_token": item["receipt_token"]}).status_code, 200)
        version = self.client.get(base, headers=headers).json()["state_version"]
        accepted = self.client.post(base + "/characters/actor-a/commands", headers=headers,
            json={"command_id": "preview-one", "expected_state_version": version, "message": "界面演示。"})
        self.assertEqual(accepted.status_code, 202)
        turn = accepted.json(); self.assertEqual(turn["status"], "waiting_input")
        response = self.client.post(base + "/turns/" + turn["turn_id"] + "/confirmations", headers=headers,
            json={"request_id": turn["pending"]["request_id"], "expected_state_version": version, "decision": "confirm"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["pending"])

    def test_unsupported_routes_never_fall_through_to_live_service_factories(self):
        with patch("src_test.adapter.api.runtime_app.runtime_services", side_effect=AssertionError("live runtime")), \
             patch("src_test.adapter.api.runtime_app.default_opening_service", side_effect=AssertionError("live opening")), \
             patch("src_test.adapter.api.runtime_app.default_feed_service", side_effect=AssertionError("live feed")), \
             patch("src_test.adapter.api.runtime_app.default_dossier_service", side_effect=AssertionError("live dossier")), \
             patch("src_test.adapter.api.runtime_app.default_presentation_service", side_effect=AssertionError("live presentation")), \
             patch("src_test.adapter.api.runtime_app.default_entry_service", side_effect=AssertionError("live entry")):
            headers = self.auth()
            self.assertEqual(self.client.get("/runtime/sessions/room-a/opening", headers=headers).status_code, 200)
            for path in ("/runtime/preparations/not-a-task", "/runtime/sessions/room-a/opening/plans"):
                self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
            self.assertEqual(self.client.get("/runtime/scenarios", headers=headers).status_code, 200)
            dossier = self.client.get("/runtime/sessions/room-a/characters/actor-a/dossier", headers=headers)
            self.assertEqual(dossier.status_code, 200)
            self.assertIn("艾琳", dossier.json()["sheet"]["name"])
            item = self.client.get("/runtime/sessions/room-a/feed", headers=headers).json()["items"][0]
            presentation = self.client.get("/runtime/sessions/room-a/characters/actor-a/presentation/"+item["message_id"], headers=headers)
            self.assertEqual(presentation.status_code, 200)
            self.assertEqual(self.client.get('/runtime/sessions/room-a/entry-view',headers=headers).status_code,200)
            self.assertEqual(self.client.get("/preview-status").json()["game_sql_calls"], 0)

    def test_reject_plaintext_account_file_and_remote_origin(self):
        with self.assertRaises(ValueError):
            account_config({**self.account, "password": "never-save-plaintext"})
        with self.assertRaises(ValueError):
            create_preview_app(self.account, "https://example.com")

    def test_interactive_demo_settles_once_and_exposes_actual_saved_effects(self):
        with TestClient(create_preview_app(self.account,"http://127.0.0.1:5770",interactive=True)) as client:
            headers={"Authorization":"Bearer "+client.post('/runtime/auth/login',json={"login":"preview-user","password":"preview-unit-test-only"}).json()['access_token']}
            base='/runtime/sessions/room-a';first=client.get(base+'/feed',headers=headers).json()['items'][0]
            client.post(base+'/feed/'+first['message_id']+'/ack',headers=headers,json={'receipt_token':first['receipt_token']})
            version=client.get(base,headers=headers).json()['state_version']
            turn=client.post(base+'/characters/actor-a/commands',headers=headers,json={'command_id':'interactive-test','expected_state_version':version,'message':'演示'}).json()
            path=base+'/turns/'+turn['turn_id']+'/confirmations'
            body={'request_id':turn['pending']['request_id'],'expected_state_version':version,'decision':'confirm'}
            self.assertEqual(client.post(path,headers=headers,json=body).status_code,200)
            self.assertEqual(client.post(path,headers=headers,json=body).status_code,200)
            dossier=client.get(base+'/characters/actor-a/dossier',headers=headers).json()
            self.assertEqual(dossier['sheet']['vitals']['sanity'],52)
            messages=client.get(base+'/feed',headers=headers).json()['items'];self.assertEqual(len(messages),2)
            effects=client.get(base+'/characters/actor-a/presentation/'+messages[-1]['message_id'],headers=headers).json()['effects']
            self.assertEqual(next(e['value'] for e in effects if e['kind']=='dice'),100)
            self.assertEqual(next(e['resource_id'] for e in effects if e['kind']=='scene'),'archive-interior')
