"""Formal HTTP, composition and finite workers; model replies are explicit doubles."""

from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from src_test.adapter.api.main import create_app
from src_test.adapter.api.runtime_app import create_runtime_app
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorModelUnavailable
from src_test.domain.game.jobs import JobConflict
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.game_service import GameService
from src_test.service.harness.narration_context import fact
from src_test.service.job_service import JobService
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.fakes_runtime import MemoryDatabase
from tests.review_fixtures import review_reply
from tests.settlement_fixtures import seed_settlement_rooms
from tests.test_director_actions import call
from tests.test_narration_runner import verdict


def settings():
    return load_settings(Path("unused-c008-test.env"), environ={"COC_DIRECTOR_MODEL":"test-only",
        "COC_MAX_MODEL_CALLS":"6","COC_NARRATION_RENDER_MODE":"model_rewrite"})


def scripted_harness(work, *, database=None, source="quote", phase="phase_a", review="approve", disclosures=True):
    text = "仅本次获准的普通交谈。"
    intent = {"steps":[{"kind":"record_occurrence", "value":{"event_id":"talk", "category":"npc_statement",
        "description":"程序验证中的普通交谈。", "evidence":[{"kind":"source_excerpt", "id":source}]}}],
        "disclosures":[{"text":text, "character_ids":["actor-a"], "source_event_ids":["talk"]}] if disclosures else []}
    models = [ScriptedDirectorModel([call("propose_settlement", intent),
        {"content":json.dumps(draft_data(phase, source_ids=(source,)))}], database=database),
        ScriptedDirectorModel([review_reply(review, source=source)], database=database),
        ScriptedDirectorModel([{"content":text}], database=database),
        ScriptedDirectorModel([], database=database)]
    # Bind the output verdict to the actual saved receipt, not a guessed identifier.
    def output_review(count, messages):
        with work() as unit:
            receipts = [r for r in unit.events.list(room[0], limit=1000) if r.payload.get("record_type")=="settlement_receipt"]
        from src_test.domain.game.settlement import receipt_from_record
        receipt = receipt_from_record(receipts[-1])
        models[3].replies.append(verdict(fact(receipt, 0, receipt.proposal.disclosures[0]).ref))
    room = ["room-a"]
    models[3].hook = output_review
    harness = assemble_harness(work, settings(), director_model=models[0], review_model=models[1],
        narration_model=models[2], output_model=models[3], director_semantic_version=4)
    return harness, models, room


class GameEntryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        with self.db.work() as work:
            self.owner, self.player, self.other = seed_settlement_rooms(work)
            work.commit()
        passwords = ScryptPasswords()
        encoded = passwords.hash("entry-test-password")
        for key, account in self.db.data["accounts"].items():
            self.db.data["accounts"][key] = account.model_copy(update={"password_hash":encoded})
        self.auth = AuthService(self.db.work, passwords)
        self.game = GameService(self.db.work)
        self.client = TestClient(create_app(create_runtime_app(self.auth, SessionService(self.db.work),
            turn_service=self.game)), raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.token = self.auth.login(self.player.user_id, "entry-test-password").access_token
        self.headers = {"Authorization":"Bearer "+self.token}
        self.path = "/runtime/sessions/room-a/characters/actor-a/commands"
        self.command = {"command_id":"entry-command", "expected_state_version":2, "message":"我尝试普通交谈。"}

    def accepted(self):
        response = self.client.post(self.path, headers=self.headers, json=self.command)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def status(self, turn):
        return self.client.get("/runtime/sessions/room-a/turns/"+turn, headers=self.headers)

    def test_repeat_http_command_reuses_turn_and_never_invokes_model(self):
        with patch("src_test.infrastructure.llm.director_model.CompatibleDirectorModel.respond") as model:
            first = self.accepted()
            self.assertEqual(self.accepted(), first)
            model.assert_not_called()
        self.assertEqual(first["processing"], {"director":"queued", "narration":"not_queued",
            "publication":"not_queued", "needs_attention":False})
        self.assertEqual(len(self.db.data["turns"]), 1)

    def test_uninitialized_room_cannot_enqueue_formal_action(self):
        self.db.data["states"].pop(("room-a", "progress", "current"))
        before = deepcopy(self.db.data)
        response = self.client.post(self.path, headers=self.headers, json=self.command)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error":"state_not_initialized"})
        self.assertEqual(before, self.db.data)

    def test_all_legacy_writes_reads_and_logs_are_retired_without_side_effects(self):
        before = deepcopy(self.db.data)
        with patch("src_test.adapter.api.chat_router.get_agent", side_effect=AssertionError("legacy invoked")):
            for method, path in (("POST","/chat/send"), ("POST","/chat/init"),
                    ("POST","/chat/scene/new"), ("POST","/chat/scene/exit"), ("POST","/chat/reset-all"),
                    ("GET","/chat/logs"), ("POST","/chat/logs/clear"), ("GET","/chat/log-file"),
                    ("GET","/chat/scenes/available"), ("GET","/chat/scene"), ("POST","/auth/login"),
                    ("GET","/auth/verify"), ("GET","/auth/me"), ("GET","/api/player/actor-a"),
                    ("POST","/api/skills"), ("POST","/api/skill/query"), ("GET","/api/equipments/actor-a")):
                with self.subTest(path=path):
                    response = self.client.request(method, path, json={"private":"do-not-echo"}, headers=self.headers)
                    self.assertEqual(response.status_code, 410)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertNotIn("do-not-echo", response.text)
        self.assertEqual(before, self.db.data)

    def test_api_lifespan_and_health_do_not_warm_old_database_or_start_models(self):
        with patch("src_test.adapter.runtime_services.mysql_connection_factory") as connection, \
                patch("src_test.infrastructure.llm.director_model.CompatibleDirectorModel.respond") as model:
            with TestClient(create_app()) as client:
                self.assertEqual(client.get("/health").status_code, 200)
                self.assertEqual(client.get("/chat/health").status_code, 200)
            connection.assert_not_called()
            model.assert_not_called()

    def test_formal_http_and_worker_complete_settlement_then_prepare_output_once(self):
        turn = self.accepted()["turn_id"]
        harness, models, _ = scripted_harness(self.db.work, database=self.db)
        executor = harness.executor(worker_id="entry-test")
        self.assertTrue(executor.run_once())
        settled = self.status(turn).json()
        self.assertEqual(settled["status"], "completed")
        self.assertEqual(settled["processing"]["narration"], "queued")
        self.assertEqual(len(self.db.data["outbox"]), 0)
        self.assertTrue(executor.run_once())
        prepared = self.status(turn).json()
        self.assertEqual(prepared["processing"]["narration"], "succeeded")
        self.assertEqual(prepared["processing"]["publication"], "queued")
        self.assertEqual(len(self.db.data["outbox"]), 1)
        self.assertFalse(executor.run_once())
        self.assertEqual([m.calls for m in models], [2, 1, 1, 1])
        first_input = models[0].requests[0]
        self.assertIn("轻量进度判断", first_input[0]["content"])
        frame = json.loads(first_input[1]["content"])
        self.assertIn("当前确认阶段", frame["runtime_confirmed"])
        self.assertEqual(frame["references"]["confirmed_phase_id"], "phase_a")
        self.assertIsInstance(frame["scenario_guide_not_history"], str)
        events = frame["references"]["events"]
        self.assertEqual(list(events), ["event_a"])
        self.assertIn("关键事件", events["event_a"])
        self.assertEqual(frame["untrusted_player_input"], self.command["message"])
        self.assertNotIn("scope", frame)
        self.assertNotIn("harness_execution_budget", json.dumps(models[0].requests))
        review = json.loads(models[1].requests[0][1]["content"])
        self.assertNotIn("binding", review)
        self.assertNotIn("state_entity_index", review)
        self.assertIsInstance(review["scoped_input"]["runtime_confirmed"], str)
        self.assertNotIn("expected_state_version", review["unapproved_settlement"])
        self.assertNotIn("# 关键阶段推进核对", json.dumps(models[0].requests, ensure_ascii=False))
        self.assertEqual(self.accepted(), prepared)
        self.assertEqual(len(self.db.data["outbox"]), 1)
        self.assertEqual(self.db.active_works, 0)

    def test_rejected_review_is_terminal_and_does_not_automatically_rebill(self):
        turn = self.accepted()["turn_id"]
        before = deepcopy(self.db.data["events"])
        harness, models, _ = scripted_harness(self.db.work, database=self.db, review="reject")
        executor = harness.executor(worker_id="rejected-test")
        self.assertTrue(executor.run_once())
        self.assertFalse(executor.run_once())
        view = self.status(turn).json()
        self.assertTrue(view["processing"]["needs_attention"])
        self.assertEqual(view["processing"]["director"], "failed")
        self.assertEqual(view["status"], "ready")
        self.assertEqual([m.calls for m in models], [2,1,0,0])
        self.assertEqual(before, self.db.data["events"])
        self.assertFalse(self.db.data["outbox"])

    def test_model_configuration_failure_stops_job_without_raw_error_exposure(self):
        turn = self.accepted()["turn_id"]
        harness, models, _ = scripted_harness(self.db.work, database=self.db)
        models[0].replies = [DirectorModelUnavailable("PRIVATE_PROVIDER_ERROR")]
        self.assertTrue(harness.executor(worker_id="fail-test").run_once())
        view = self.status(turn)
        self.assertTrue(view.json()["processing"]["needs_attention"])
        self.assertNotIn("PRIVATE_PROVIDER_ERROR", view.text)
        self.assertEqual(models[0].calls, 1)

    def test_empty_approved_disclosure_completes_without_narrator_or_publication(self):
        turn = self.accepted()["turn_id"]
        harness, models, _ = scripted_harness(self.db.work, database=self.db, disclosures=False)
        executor = harness.executor(worker_id="empty-test")
        self.assertTrue(executor.run_once())
        self.assertTrue(executor.run_once())
        view = self.status(turn).json()
        self.assertEqual(view["processing"]["narration"], "succeeded")
        self.assertEqual(view["processing"]["publication"], "not_queued")
        self.assertEqual([m.calls for m in models], [2,1,0,0])

    def test_shared_composition_keeps_role_scopes_and_budgets_separate(self):
        harness, models, _ = scripted_harness(self.db.work)
        director = harness.reviewed_director.director
        reviewer = harness.reviewed_director.reviewer
        self.assertIn("memory_save", [t["name"] for t in director.tools])
        self.assertIn("load_skill", [t["name"] for t in director.tools])
        self.assertNotIn("memory_save", [t["name"] for t in reviewer.tools])
        self.assertNotIn("load_skill", [t["name"] for t in reviewer.tools])
        self.assertEqual([t["name"] for t in harness.narrator.contexts.tool_specs()], ["narration_history"])
        self.assertIs(director.runtime_budget, reviewer.runtime_budget)
        self.assertIs(director.runtime_budget, harness.narrator.runtime_budget)
        self.assertIsNot(models[1], models[3])

    def test_player_cannot_start_worker_write_phase_or_read_private_results(self):
        first = self.accepted()
        base = "/runtime/sessions/room-a/turns/"+first["turn_id"]
        for suffix in ("/start", "/complete", "/worker", "/run", "/result", "/draft", "/review"):
            self.assertEqual(self.client.post(base+suffix, headers=self.headers, json={}).status_code, 404)
        for private in ("execution_id", "lease_id", "input_refs", "result_refs", "review_id", "staged_proposal"):
            self.assertNotIn(private, self.status(first["turn_id"]).text)

    def test_actor_revocation_after_acceptance_prevents_worker_execution(self):
        turn = self.accepted()["turn_id"]
        SessionService(self.db.work).assign_character(self.owner, "room-a", "actor-a", self.other.user_id)
        harness, models, _ = scripted_harness(self.db.work)
        self.assertFalse(harness.executor(worker_id="revoked-test").run_once())
        self.assertEqual([m.calls for m in models], [0,0,0,0])
        self.assertEqual(self.status(turn).status_code, 403)

    def test_job_stop_rejects_stale_claim_and_does_not_cancel_committed_facts(self):
        turn = self.accepted()["turn_id"]
        jobs = JobService(self.db.work)
        with self.db.work() as work:
            job = work.jobs.for_turn("room-a", turn, "director")
        claim = jobs.claim("room-a", job.job_id, worker_id="stopped-test")
        jobs.stop(claim)
        with self.assertRaises(JobConflict):
            jobs.stop(claim)
        self.assertEqual(self.db.data["sessions"]["room-a"].state_version, 2)

    def test_next_director_waits_for_real_publication_without_fake_acknowledgment(self):
        self.accepted()
        harness, models, _ = scripted_harness(self.db.work, database=self.db)
        executor = harness.executor(worker_id="prior-output-test")
        executor.run_once()
        executor.run_once()
        self.command = {**self.command, "command_id":"next-turn", "expected_state_version":3}
        queued = self.accepted()
        self.assertEqual(queued["processing"]["director"], "queued")
        self.assertFalse(executor.run_once())
        self.assertEqual([m.calls for m in models], [2,1,1,1])
