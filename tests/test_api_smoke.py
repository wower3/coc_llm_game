"""Official route checks; no database warm-up or model invocation."""

import unittest

from fastapi.testclient import TestClient

from src_test.adapter.api.main import app


class APISmokeTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_health_routes_without_initializing_agent(self):
        from src_test.adapter.api import chat_router

        self.assertIsNone(chat_router._agent)
        for path in ("/health", "/chat/health", "/api/health"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        self.assertIsNone(chat_router._agent)

    def test_verify_requires_authentication(self):
        self.assertEqual(self.client.get("/auth/verify").status_code, 410)
        self.assertEqual(self.client.get("/runtime/auth/me").status_code, 401)
        self.assertEqual(self.client.get("/runtime/sessions/unknown-room").status_code, 401)


if __name__ == "__main__":
    unittest.main()
