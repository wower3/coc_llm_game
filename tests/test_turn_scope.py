"""One turn may span multiple reviews, roll confirmations and worker processes."""
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
import re
import unittest
from unittest.mock import patch

from src_test.domain.game.director import DirectorConflict, DirectorModelUnavailable
from src_test.service.harness.director_runner import work_id
from src_test.service.turn_service import TurnService
from tests import test_confirmed_rolls as rolls, test_ending_flag as opening, test_modify_value as values
from tests.test_director_actions import call


def prepare(amount=-2, key="hp"):
    return call("run_action", {"action": "modify_value", "arguments": values.change(amount=amount)}, key)


def proposal(ops, key="revised"):
    return call("propose_turn", {"settlement": {"scene_after": "甲地", "facts": "擦伤了手臂。"},
                                 "evidence": ["quote"], "operations": ops, "reply": "你擦伤了手臂。"}, key)


class Reuse:
    def for_messages(self, messages):
        refs = set(re.findall(r"op-[0-9a-f]{24}", json.dumps(messages, ensure_ascii=False)))
        ref, = refs
        self.ref = ref
        return proposal([ref])


def resume_in_child(data, claim):
    from src_test.service.job_service import JobExecution, JobService
    from tests.fakes_runtime import MemoryDatabase

    fixture = opening.DeclaredEnding()
    fixture.db = MemoryDatabase()
    fixture.db.data = data
    key = claim.session_id, "director", work_id(claim.turn_id)
    row = data["states"][key]
    data["states"][key] = row.model_copy(update={"payload": json.loads(json.dumps(row.payload))})
    runtime, model, _ = fixture.harness([Reuse()])
    execution = JobExecution(JobService(fixture.db.work), claim)
    result = runtime.reviewed_director.run(execution, retry_failed=True)
    with fixture.db.work() as work:
        turn = work.turns.get(claim.session_id, claim.turn_id)
        sheet = work.states.get(claim.session_id, "character", turn.character_id).payload["current"]["sheet"]
        return result.status, model.calls, sheet["vitals"]["hit_points"], "tool_state" in work.states.get(*key).payload


class TurnScopeTests(unittest.TestCase):
    version = opening.DeclaredEnding.version
    harness = opening.DeclaredEnding.harness
    sheet = values.ReviewedValue.sheet
    read = rolls.ConfirmedRollTests.read
    answer = rolls.ConfirmedRollTests.answer
    claim = rolls.ConfirmedRollTests.claim

    def setUp(self):
        opening.DeclaredEnding.setUp(self)
        self.fixture = self.f
        self.initial = self.sheet()
        self.execution = opening.execution(self.f, "跌倒了，查看伤势", self.version())
        self.begin = [call("skill", {"name": "scene-state"}, "skill"), prepare()]

    def row(self):
        return self.db.data["states"][self.f.room, "director", work_id(self.execution.claim.turn_id)]

    def check_complete(self, result, hp):
        self.assertEqual(result.status, "completed")
        self.assertNotIn("tool_state", self.row().payload)
        self.assertEqual(self.sheet()["vitals"]["hit_points"], hp)
        with self.db.work() as work:
            receipts = [r for r in work.events.recent(self.f.room, limit=50)
                        if r.payload.get("record_type") == "settlement_receipt"]
        self.assertEqual(len(receipts), 1)
        steps = receipts[0].payload["proposal"]["steps"]
        self.assertEqual(sum(x["kind"] == "modify_value" for x in steps), int(hp != 10))

    def revision(self, *replies):
        h, model, reviewer = self.harness([*self.begin, values.Submit(self, 1), *replies])
        reviewer.replies.insert(0, {"content": json.dumps({"verdict": "revise", "feedback": "修正本版。"})})
        return h.reviewed_director, model, reviewer

    def test_review_reuses_live_scope_and_presents_previous_ref(self):
        reuse = Reuse()
        runner, model, reviewer = self.revision(reuse)
        with patch.object(runner.director, "_new_scope", wraps=runner.director._new_scope) as factory:
            self.check_complete(runner.run(self.execution), 8)
            self.assertEqual(factory.call_count, 1)
        self.assertEqual((model.calls, reviewer.calls), (4, 2))
        self.assertIn(reuse.ref, json.dumps(model.requests[-1][-2], ensure_ascii=False))
        self.assertEqual(reviewer.requests[0][:-2], model.requests[-1][:-1])
        self.assertEqual(json.loads(model.requests[-1][-1]["content"]), {"status":"revise", "feedback":"修正本版。"})
        self.assertEqual(reviewer.requests[1][:len(model.requests[-1])], model.requests[-1])
        self.assertEqual(runner.run(self.execution).status, "completed")
        self.assertEqual(self.sheet()["vitals"]["hit_points"], 8)

    def test_replace_without_reloading_skill(self):
        runner, model, reviewer = self.revision(prepare(-1, "hp2"), values.Submit(self, 1))
        self.check_complete(runner.run(self.execution), 9)
        self.assertEqual(model.calls, 5)
        self.assertIn("10 → 9", json.dumps(reviewer.requests[-1], ensure_ascii=False))

    def test_omit_superseded_ref(self):
        runner, _, _ = self.revision(proposal([]))
        self.check_complete(runner.run(self.execution), 10)

    def test_restart_between_revision_and_resubmission(self):
        runner, _, _ = self.revision(DirectorModelUnavailable())
        self.assertEqual(runner.run(self.execution).status, "director_stopped")
        self.assertEqual(self.sheet(), self.initial)
        saved = self.row().payload["tool_state"]
        reuse = Reuse()
        h, model, _ = self.harness([reuse])
        self.check_complete(h.reviewed_director.run(self.execution, retry_failed=True), 8)
        self.assertEqual(model.calls, 1)
        self.assertIn(reuse.ref, saved["prepared"])

    def test_new_python_process_only_needs_saved_data_and_claim(self):
        runner, _, _ = self.revision(DirectorModelUnavailable())
        self.assertEqual(runner.run(self.execution).status, "director_stopped")
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as worker:
            result = worker.submit(resume_in_child, self.db.data, self.execution.claim).result(timeout=60)
        self.assertEqual(result, ("completed", 1, 8, False))

    def test_abandon_releases_unsettled_state(self):
        h, _, _ = self.harness([*self.begin, DirectorModelUnavailable()])
        self.assertEqual(h.reviewed_director.run(self.execution).status, "director_stopped")
        self.assertIn("tool_state", self.row().payload)
        with self.db.work() as work:
            turn = work.turns.active(self.f.room)
        TurnService(self.db.work).abandon(self.f.room, turn.turn_id, expected_revision=turn.revision)
        self.assertNotIn("tool_state", self.row().payload)
        self.assertEqual(self.sheet(), self.initial)

    def test_tampered_intent_fails_before_model_call(self):
        h, _, _ = self.harness([*self.begin, DirectorModelUnavailable()])
        self.assertEqual(h.reviewed_director.run(self.execution).status, "director_stopped")
        row = self.row()
        payload = row.payload
        next(iter(payload["tool_state"]["prepared"].values()))["arguments"]["value"] = -6
        with self.db.work() as work:
            work.states.put(self.f.room, "director", row.entity_id, payload, expected_version=row.version)
            work.commit()
        new, model, _ = self.harness([])
        with self.assertRaises(DirectorConflict):
            new.reviewed_director.run(self.execution, retry_failed=True)
        self.assertEqual(model.calls, 0)
        self.assertEqual(self.sheet(), self.initial)

    def test_turn_binding_cannot_be_transplanted(self):
        from src_test.domain.game.director import DirectorRun
        from src_test.service.harness.turn_scope import TurnScope
        from types import SimpleNamespace

        h, _, _ = self.harness([*self.begin, DirectorModelUnavailable()])
        self.assertEqual(h.reviewed_director.run(self.execution).status, "director_stopped")
        saved = DirectorRun.model_validate(self.row().payload)
        with self.db.work() as work:
            binding = work.session_bindings.get(self.f.room)
        with self.assertRaises(DirectorConflict):
            TurnScope().acquire(SimpleNamespace(binding=binding),
                                saved.model_copy(update={"turn_id": "another-turn"}), self.fail)

    def confirm(self, restart):
        check = call("check", {"goal": "观察伤口", "attribute": "strength", "reason": "判断受伤情况"}, "ask")
        h, model, _ = self.harness([*self.begin, check, Reuse()])
        self.assertEqual(h.reviewed_director.run(self.execution).status, "waiting_input", model.requests[-1][-1]["content"][:300])
        self.assertEqual(self.sheet(), self.initial)
        self.assertIn("prepared", self.row().payload["tool_state"])
        self.answer(self.execution, "confirm")
        if restart:
            h, model, _ = self.harness([Reuse()])
        self.check_complete(h.reviewed_director.run(self.claim(self.execution)), 8)
        self.assertIn("packet_rebuilt" if restart else "prefix_reused",
                      [event["code"] for event in self.row().payload["trace"]])
        with self.db.work() as work:
            self.assertEqual(len(work.checks.for_turn(self.f.room, self.execution.claim.turn_id)), 1)

    def test_time_operation_keeps_event_reference_after_restart(self):
        advance = call("run_action", {"action": "prepare_time_advance",
                                      "arguments": {"minutes": 5, "source_event": "e1"}}, "time")
        old, _, _ = self.harness([self.begin[0], advance, DirectorModelUnavailable()])
        self.assertEqual(old.reviewed_director.run(self.execution).status, "director_stopped")
        state = self.row().payload["tool_state"]
        intent, = state["prepared"].values()
        self.assertEqual(intent["arguments"]["amount"], 5)
        new, _, _ = self.harness([Reuse()])
        self.check_complete(new.reviewed_director.run(self.execution, retry_failed=True), 10)
        with self.db.work() as work:
            self.assertEqual(work.states.get(self.f.room, "world", "current").payload["elapsed_minutes"], 5)

    def test_memory_aliases_survive_json_round_trip_without_copying_source_text(self):
        from types import SimpleNamespace
        from src_test.domain.game.director import DirectorToolState
        from src_test.service.harness.turn_scope import restore

        source = dict(kind="occurrence", id="event-1", content_hash="f" * 64)
        state = DirectorToolState(binding="test", loaded=(), prepared={}, memory_sources={"m1": source})
        scope = SimpleNamespace(available=set(), loaded=set(), memory_sources={}, memory_refs={})
        restore(scope, DirectorToolState.model_validate_json(state.model_dump_json()))
        self.assertEqual(scope.memory_sources["m1"], source)
        self.assertEqual(scope.memory_refs[("occurrence", "event-1", "f" * 64)], "m1")

    def test_confirm_with_live_prefix(self):
        self.confirm(False)

    def test_confirm_with_new_worker(self):
        self.confirm(True)
