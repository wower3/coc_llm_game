"""CHG384-T: 0.17.0 隔离 HTTP 接口测试（FastAPI TestClient + 独立临时 SQLite + 真实 Node Flow）。
不调用真实模型，不使用用户 Cookie，不触碰常驻服务或用户房间。
"""
import tempfile
import unittest
import sqlite3
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient

from demos.combat.src.app import create_app
from demos.combat.src.storage import Store
from demos.combat.src import weapons
from demos.combat.tests.test_combat_demo import Sequence as FixedRng


class CHG384HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "http_chg384_t.sqlite3"
        self.rng = FixedRng(0, 2, 9, 5, 4, 9, 9, 9, 9, 9, 9)
        self.app = create_app(
            self.db,
            catalogue=weapons._catalogue(),
            randbelow=self.rng,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_healthz_reports_0_17_0_protocol_and_cookie_isolation(self):
        resp = self.client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["protocol"], "combat-demo-0.17.0")
        self.assertIn("profile", body)
        self.assertTrue(body["profile"])

    def test_saved_roll_locks_card_across_restart_and_retry(self):
        pub=self.client.post("/api/new",json={"mode":"rules","opening":"attack"}).json()
        start={"command_id":"plan","action":"attack","target_ref":"1","expected_version":pub["version"]}
        plan=self.client.post("/api/action",json=start).json()
        ref=plan["confirmation"]["ref"]
        confirm={"command_id":"roll","action":"confirm","expected_version":plan["version"],"confirmation_ref":ref}
        with patch.object(self.app.state.combat.store,"save",side_effect=sqlite3.OperationalError("commit failed")):
            self.assertEqual(self.client.post("/api/confirm",json=confirm).status_code,503)
        self.assertEqual(self.rng.calls,4)
        with TestClient(create_app(self.db,catalogue=weapons._catalogue(),randbelow=self.rng)) as client:
            client.cookies.update(self.client.cookies)
            saved=client.get("/api/state").json()
            self.assertEqual(saved["confirmation"]["ref"],ref)
            self.assertTrue(saved["confirmation"]["roll_saved"])
            self.assertFalse(saved["confirmation"]["modifiable"])
            self.assertEqual(saved["rolls"],[])
            self.assertEqual(client.post("/api/action",json=start).json(),saved)
            for i,path in enumerate(("/api/modify","/api/combat/modify","/api/action")):
                edit={**confirm,"command_id":f"edit_{i}","action":"modify"}
                if i==0:
                    del edit["confirmation_ref"]
                rejected=client.post(path,json=edit)
                self.assertEqual(rejected.status_code,409)
                self.assertIn("already_resolved",rejected.json()["detail"])
            self.assertEqual(client.get("/api/state").json(),saved)
            retry={**confirm,"command_id":"retry"}
            next_card=client.post("/api/confirm",json=retry).json()
            self.assertEqual(next_card["confirmation"]["kind"],"damage")
            self.assertFalse(next_card["confirmation"].get("roll_saved"))
            self.assertEqual(len(next_card["rolls"]),2)
            self.assertEqual(client.post("/api/confirm",json=retry).json(),next_card)
            self.assertEqual(self.rng.calls,4)

    def test_modify_commit_rechecks_evidence_from_another_writer(self):
        pub=self.client.post("/api/new",json={"mode":"rules","opening":"attack"}).json()
        plan=self.client.post("/api/action",json={"command_id":"start","action":"attack",
            "target_ref":"1","expected_version":pub["version"]}).json()
        ref=plan["confirmation"]["ref"]
        combat=self.app.state.combat
        save=combat.store.save
        def concurrent_roll(sid,version,state,**kwargs):
            # Simulate another worker committing the roll just before the undo commits.
            other=Store(self.db)
            _,original=other.state(sid)
            combat.engine.confirm(sid,original,ref)
            return save(sid,version,state,**kwargs)
        with patch.object(combat.store,"save",side_effect=concurrent_roll):
            result=self.client.post("/api/modify",json={"command_id":"undo","action":"modify",
                "expected_version":plan["version"],"confirmation_ref":ref})
        self.assertEqual(result.status_code,409)
        saved=self.client.get("/api/state").json()
        self.assertEqual(saved["version"],plan["version"])
        self.assertEqual(saved["confirmation"]["ref"],ref)
        self.assertTrue(saved["confirmation"]["roll_saved"])
        self.assertFalse(saved["confirmation"]["modifiable"])
        self.assertEqual(self.rng.calls,4)

    def test_rules_session_attack_cancel_confirm_replay_and_projection(self):
        r0 = self.client.post("/api/new", json={"mode": "rules", "opening": "attack", "scenario": "duel", "loadout": "club"})
        self.assertEqual(r0.status_code, 200)
        self.assertIn("combat_demo_0_17_0", r0.cookies)
        pub = r0.json()
        enemy = next(a for a in pub["actors"] if a["id"] == "1")
        self.assertIn("can_participate", enemy)
        self.assertNotIn("hp", enemy)
        self.assertNotIn("skills", enemy)

        # Rules mode rejects question (0 model calls)
        rq = self.client.post(
            "/api/question",
            json={"command_id": "q1", "expected_version": pub["version"], "action": "message", "request_kind": "question", "message": "能问吗"},
        )
        self.assertEqual(rq.status_code, 422)

        # Attack -> confirmation card
        r1 = self.client.post(
            "/api/action",
            json={"command_id": "c1", "expected_version": pub["version"], "action": "attack", "target_ref": "1"},
        )
        self.assertEqual(r1.status_code, 200)
        p1 = r1.json()
        self.assertEqual(p1["confirmation"]["kind"], "exchange_check")
        self.assertTrue(p1["confirmation"]["modifiable"])
        stale=self.client.post("/api/modify",json={"command_id":"stale","expected_version":p1["version"],
            "action":"modify","confirmation_ref":"another_card"})
        self.assertEqual(stale.status_code,409)
        self.assertEqual(self.client.get("/api/state").json(),p1)

        # Button cancel (modify) -> 0 dice rolled, player keeps action
        r_mod = self.client.post(
            "/api/action",
            json={"command_id": "c_mod", "expected_version": p1["version"], "action": "modify", "confirmation_ref": p1["confirmation"]["ref"]},
        )
        self.assertEqual(r_mod.status_code, 200)
        p_mod = r_mod.json()
        self.assertIsNone(p_mod["confirmation"])
        self.assertEqual(self.rng.calls, 0)
        self.assertIn("attack", p_mod["allowed"])

        # Re-attack -> confirm skill -> confirm damage -> replay idempotency
        r2 = self.client.post(
            "/api/action",
            json={"command_id": "c2", "expected_version": p_mod["version"], "action": "attack", "target_ref": "1"},
        )
        p2 = r2.json()
        r3 = self.client.post(
            "/api/action",
            json={"command_id": "c3", "expected_version": p2["version"], "action": "confirm", "confirmation_ref": p2["confirmation"]["ref"]},
        )
        self.assertEqual(r3.status_code, 200)
        p3 = r3.json()
        self.assertEqual(p3["confirmation"]["kind"], "damage")
        self.assertFalse(p3["confirmation"]["modifiable"])

        # Exact replay of c3 returns same receipt without extra rolls
        calls_before = self.rng.calls
        r3_dup = self.client.post(
            "/api/action",
            json={"command_id": "c3", "expected_version": p2["version"], "action": "confirm", "confirmation_ref": p2["confirmation"]["ref"]},
        )
        self.assertEqual(r3_dup.status_code, 200)
        self.assertEqual(r3_dup.json(), p3)
        self.assertEqual(self.rng.calls, calls_before)

        # Confirm damage -> completes cleanly
        r4 = self.client.post(
            "/api/action",
            json={"command_id": "c4", "expected_version": p3["version"], "action": "confirm", "confirmation_ref": p3["confirmation"]["ref"]},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertFalse(r4.json()["paused"])


if __name__ == "__main__":
    unittest.main()
