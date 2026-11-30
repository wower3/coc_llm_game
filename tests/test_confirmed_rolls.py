"""Formal confirmation and scenario-bound hidden checks with explicit test rolls."""

import json
import re
import unittest

from src_test.domain.game.checks import CheckConflict, CheckRequest
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.service.check_service import CheckService
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.job_service import JobExecution, JobService
from tests.check_fixtures import SequenceRandom
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import approved_slice
from tests.opening_fixtures import NewOpeningRoom
from tests.review_fixtures import review_context
from tests.test_director_actions import call
from tests.test_encounter_rules import configure, start


def test_bundle():
    base = approved_slice()
    definition = ScenarioPackage.model_validate({**base.definition.model_dump(),
        "version": "hidden-protocol-test", "hidden_checks": [{
            "id": "protocol_hidden", "phase_id": "phase_cemetery_visit",
            "trigger": "仅测试独立的主持裁定。", "purpose": "程序验证用途。",
            "secrecy_reason": "校验未授权受众无法读取骰点。", "player_view": "只描述可见表现。",
            "plan": {"kind": "percentile", "field": {"kind": "attribute", "key": "intelligence"}},
            "source_refs": ["ex_psychology"],
        }]})
    confirmation = base.confirmation.model_copy(update={
        "version": definition.version, "package_content_sha256": digest(definition.model_dump(mode="json")),
    })
    return ConfirmedScenario(definition=definition, confirmation=confirmation, sources=base.sources)


class ConfirmedRollTests(unittest.TestCase):
    def room(self, *, hidden=False, skills=None):
        self.db = MemoryDatabase()
        room = NewOpeningRoom(self.db.work, bundle=test_bundle() if hidden else None)
        self.addCleanup(room.client.close)
        configure(room)
        if skills is not None:
            actor = room.spec.characters[0]
            sheet = actor.sheet.model_copy(update={"skills": {**actor.sheet.skills, **skills}})
            room.spec = room.spec.model_copy(update={"characters": (actor.model_copy(update={"sheet": sheet}),)})
        room.prepare()
        self.assertEqual(room.initialize().status_code, 200)
        self.fixture = room
        return start(room, "action", claim=True)

    def director(self, rng, replies, *, version=7):
        model = ScriptedDirectorModel(replies, database=self.db)
        service = CheckService(self.db.work, random_below=rng, require_protocol=True)
        return DirectorRunner(self.db.work, model, actions=DirectorActions(self.db.work, checks=service),
            semantic_view=True, semantic_version=version), model

    def read(self, execution):
        f = self.fixture
        response = f.client.get(f.path + "/turns/" + execution.claim.turn_id, headers=f.player_headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def answer(self, execution, decision, *, request_id=None):
        f, view = self.fixture, self.read(execution)
        response = f.client.post(f.path + "/turns/" + execution.claim.turn_id + "/confirmations", headers=f.player_headers,
            json={"request_id": request_id or view["pending"]["request_id"], "decision": decision,
                  "expected_state_version": view["base_state_version"]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def claim(self, execution):
        jobs = JobService(self.db.work)
        return JobExecution(jobs, jobs.claim(execution.claim.session_id, execution.claim.job_id,
                                            worker_id="roll-resume", ttl_seconds=900))

    @staticmethod
    def finish(messages):
        content = messages[1]["content"]
        if "## 当前场景资料\n" in content:
            content = content.split("## 当前场景资料\n", 1)[1].split("\n\n## 玩家本轮原话", 1)[0]
        if "## 本轮已执行的检定\n" in content:
            section = content.split("## 本轮已执行的检定\n", 1)[1].split("\n\n", 1)[0]
            check_ids = re.findall(r"^\[(check-[^\]]+)\]", section, re.M)
        else:
            checks = json.loads(content).get("current_calculations_pending_settlement", [])
            check_ids = [item["check_id"] for item in checks]
        args = {"action": "继续观察", "reply": "你继续观察。"}
        if check_ids:
            args["events"] = [{"kind": "rule_result", "text": "确认过的程序结果。",
                               "evidence": check_ids}]
        return call("propose_turn", args, "finish")

    def test_public_check_executes_after_confirmation_before_next_model_call(self):
        execution = self.room()
        rng = SequenceRandom(3, 3)

        class Finish:
            for_messages = staticmethod(self.finish)

        runner, model = self.director(rng, [
            call("check", {"goal":"确定结果", "attribute":"intelligence"}, "ask"), Finish(),
        ])
        self.assertEqual(runner.run(execution).status, "waiting_input")
        self.assertEqual(rng.calls, 0)
        self.assertNotIn("public_rolls", self.read(execution))
        request_id = self.read(execution)["pending"]["request_id"]
        self.answer(execution, "confirm")
        self.answer(execution, "confirm", request_id=request_id)
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls, model.calls), ("draft_ready", 2, 2))
        self.assertEqual(self.read(execution)["public_rolls"][0]["value"], 33)
        packet = json.loads(model.requests[-1][1]["content"])
        self.assertEqual(packet["current_calculations_pending_settlement"][0]["roll"], 33)
        self.assertNotIn("confirmed_checks", packet["references"])

    def test_fixed_skill_protocol_resumes_older_confirmations_with_saved_profiles(self):
        class Finish:
            for_messages = staticmethod(self.finish)

        for version in range(7, 17):
            with self.subTest(version=version):
                execution = self.room()
                rng = SequenceRandom(3, 3)
                old, _ = self.director(rng, [call("check", {"goal": "核对结果", "attribute": "intelligence"}, "ask")],
                                       version=version)
                paused = old.run(execution)
                self.assertEqual(paused.status, "waiting_input")
                self.answer(execution, "confirm")
                replies = [Finish()]
                if version == 9:
                    replies.insert(0, call("load_skill", {"name": "resources"}, "legacy-skill"))
                if version == 10:
                    replies.insert(0, call("load_skill", {"name": "scene-state"}, "legacy-skill"))
                new, model = self.director(rng, replies, version=17)
                record = new.run(self.claim(execution))
                self.assertEqual((record.status, record.profile, rng.calls), ("draft_ready", paused.profile, 2))
                if version >= 13:
                    catalog = model.requests[0][1 if version == 16 else 2]["content"]
                    self.assertIn("<available_skills>", catalog)
                    self.assertEqual("- memory" in catalog, version >= 14)
                    self.assertEqual("<system-reminder>" in catalog, version >= 15)
                    continue
                skills = json.loads(model.requests[0][1]["content"])["references"]["skills"]
                self.assertTrue(skills)
                self.assertTrue(all(("｜" in name) == (version >= 8) for name in skills))
                if version == 9:
                    self.assertTrue(any(name.startswith("resources｜") for name in skills))
                    self.assertFalse(any(name.startswith("transactions｜") for name in skills))
                    self.assertIn("instructions", json.loads(model.requests[1][-1]["content"])["result"])
                if version == 10:
                    self.assertTrue(any(name.startswith("scene-state｜") for name in skills))
                    self.assertNotIn("available_actions", json.loads(model.requests[1][-1]["content"])["result"])

    def test_public_check_appends_the_result_to_the_original_prefix(self):
        for version, decision in ((version, decision) for version in range(12, 18)
                                  for decision in ("confirm", "cancel")):
            with self.subTest(version=version, decision=decision):
                execution = self.room()
                rng = SequenceRandom(3, 3)
                ask = call("check", {"goal": "核对结果", "attribute": "intelligence"}, "ask")
                ask["reasoning_content"] = "private provider continuity"
                case = self

                class Finish:
                    def for_messages(self, messages):
                        answer = messages[-1]
                        case.assertEqual((answer["role"], answer["tool_call_id"]), ("tool", "ask"))
                        result = json.loads(answer["content"])["result"]
                        args = {"action": "继续观察", "reply": "你继续观察。"}
                        if decision == "confirm":
                            case.assertEqual(result["roll"], 33)
                            args["events"] = [{"kind": "rule_result", "text": "确认过的程序结果。",
                                              "evidence": [result["check_id"]]}]
                        else:
                            case.assertEqual(result, {"status": "cancelled"})
                        return call("propose_turn", args, "finish")

                read = (call("skill", {"name": "transactions"}, "guide") if version >= 13
                        else call("runtime_history", {}, "history"))
                runner, model = self.director(rng, [read, ask, Finish()], version=version)
                tools = []
                respond = model.respond

                def record_tools(messages, offered):
                    tools.append(offered)
                    return respond(messages, offered)

                model.respond = record_tools
                paused = runner.run(execution)
                self.assertEqual((paused.status, rng.calls), ("waiting_input", 0))
                self.assertNotIn(ask["reasoning_content"], paused.model_dump_json())
                request_id = self.read(execution)["pending"]["request_id"]
                self.answer(execution, decision)
                self.answer(execution, decision, request_id=request_id)
                record = runner.run(self.claim(execution))
                self.assertEqual((record.status, rng.calls), ("draft_ready", 2 if decision == "confirm" else 0))
                self.assertEqual(model.requests[-1][:-2], model.requests[-2])
                if version >= 13:
                    self.assertIn('<skill_content name="transactions">',
                                  json.loads(model.requests[-2][-1]["content"])["result"]["content"])
                self.assertEqual(model.requests[-1][-2]["reasoning_content"], ask["reasoning_content"])
                self.assertEqual(tools[0], tools[1])
                self.assertEqual(tools[1], tools[2])
                self.assertIn("prefix_reused", [row.code for row in record.trace])
                self.assertNotIn(ask["reasoning_content"], record.model_dump_json())

    def test_v17_rejected_skill_returns_one_usable_key_before_confirmation(self):
        execution = self.room(skills={"spot_hidden": 55})
        rng = SequenceRandom(3, 3)

        class Finish:
            def for_messages(self, messages):
                result = json.loads(messages[-1]["content"])["result"]
                return call("propose_turn", {"action": "观察", "reply": "骰点 33，成功。", "events": [
                    {"kind": "rule_result", "text": "骰点 33，成功。", "evidence": [result["check_id"]]},
                ]}, "finish")

        runner, model = self.director(rng, [
            call("check", {"goal": "观察", "skill": "spot-hidden"}, "bad-key"),
            call("check", {"goal": "观察", "skill": "spot_hidden"}, "correct-key"),
            Finish(),
        ], version=17)
        self.assertEqual(runner.run(execution).status, "waiting_input")
        self.assertEqual(rng.calls, 0)
        feedback = json.loads(model.requests[-1][-1]["content"])
        self.assertEqual((feedback["code"], feedback["field"], feedback["suggested_key"]),
                         ("check_target_unavailable", "skill", "spot_hidden"))
        self.assertNotIn("55", json.dumps(feedback))
        self.assertIn("没有发起确认", feedback["instruction"])
        self.answer(execution, "confirm")
        resumed = self.claim(execution)
        candidate = runner.run(resumed).staged_proposal
        check_id, = candidate.check_ids
        context = review_context(self.db.work, resumed, candidate)
        reviewer_model = ScriptedDirectorModel([{"content": json.dumps({
            "verdict": "approve", "summary": "实际检定与正文一致。", "issues": [], "evidence": [check_id],
        })}])
        reviewer = SemanticReviewer(self.db.work, reviewer_model, semantic_view=True, semantic_version=7)
        self.assertEqual(reviewer.review(resumed, context, candidate).result.verdict, "approve")
        review_input = reviewer_model.requests[0][1]["content"]
        self.assertIn(f"[{check_id}]", review_input)
        self.assertIn("实际骰点或数值 33", review_input)
        self.assertNotIn("all_saved_checks", review_input)

    def test_v12_recovers_with_no_prefix_or_an_unfinished_tool_batch(self):
        class Finish:
            for_messages = staticmethod(self.finish)

        for version, replace_runner in ((12, True), (12, False), (17, True), (17, False)):
            with self.subTest(version=version, replace_runner=replace_runner):
                execution = self.room()
                rng = SequenceRandom(3, 3)
                ask = call("check", {"goal": "核对结果", "attribute": "intelligence"}, "ask")
                if not replace_runner:
                    ask["tool_calls"] += call("runtime_history", {}, "unexecuted")["tool_calls"]
                runner, _ = self.director(rng, [ask] if replace_runner else [ask, Finish()], version=version)
                self.assertEqual(runner.run(execution).status, "waiting_input")
                self.answer(execution, "confirm")
                if replace_runner:
                    runner, _ = self.director(rng, [Finish()], version=version)
                record = runner.run(self.claim(execution))
                self.assertEqual((record.status, rng.calls), ("draft_ready", 2))
                self.assertIn("packet_rebuilt", [row.code for row in record.trace])
                self.assertNotIn("prefix_reused", [row.code for row in record.trace])

    def test_san_loss_survives_pause_and_intelligence_cancellation(self):
        execution = self.room()
        rng = SequenceRandom(1, 9, 5)

        class Finish:
            for_messages = staticmethod(self.finish)

        runner, model = self.director(rng, [
            call("load_skill", {"name":"combat_sanity"}, "load"),
            call("combat_check", {"goal":"验证后续骰", "kind":"cause_sanity", "target":"form"}, "san"),
            Finish(),
        ])
        self.assertEqual(runner.run(execution).status, "waiting_input")
        self.assertEqual(rng.calls, 0)
        first = self.read(execution)["pending"]["request_id"]
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        pending = self.read(execution)
        self.assertNotEqual(pending["pending"]["request_id"], first)
        self.assertIn("智力检定", pending["pending"]["prompt"])
        self.assertEqual([(row["value"], row["loss"]) for row in pending["public_rolls"]], [(91, 6)])
        self.assertEqual((rng.calls, model.calls), (3, 2))
        self.answer(execution, "confirm", request_id=first)
        self.assertEqual(self.read(execution)["pending"], pending["pending"])
        self.answer(execution, "cancel")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls, model.calls), ("draft_ready", 3, 3))
        self.assertEqual(self.read(execution)["public_rolls"], pending["public_rolls"])
        self.assertIn("智力检定已取消", model.requests[-1][1]["content"])
        with self.db.work() as work:
            check, = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertEqual(check.outcome.effect.before - check.outcome.effect.after, 6)
            self.assertNotIn("intelligence", check.outcome.related_rolls)

    def test_hidden_rule_is_private_and_uses_saved_plan(self):
        execution = self.room(hidden=True)
        rng = SequenceRandom(1, 2)
        runner, model = self.director(rng, [
            call("hidden_check", {"rule":"missing"}, "no-rule"),
            call("hidden_check", {"rule":"protocol_hidden"}, "hidden"),
            call("hidden_check", {"rule":"protocol_hidden"}, "repeat"),
            call("propose_turn", {"action":"观察", "reply":"你继续观察。", "events":[
                {"kind":"observation","text":"调查员继续观察。","evidence":["ex_arrival"]}]}, "finish"),
        ])
        record = runner.run(execution)
        self.assertEqual((record.status, rng.calls), ("draft_ready", 2))
        self.assertIn("hidden_check_rule_not_provided", model.requests[1][-1]["content"])
        self.assertIn("暗骰", model.requests[2][-1]["content"])
        view = self.read(execution)
        self.assertNotIn("public_rolls", view)
        self.assertIsNone(view["pending"])
        with self.db.work() as work:
            check, = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertEqual(check.request.hidden_rule, "protocol_hidden")
        model = ScriptedDirectorModel([{"content":json.dumps({
            "verdict":"approve", "summary":"离线审阅结果。", "evidence":["ex_arrival"],
        })}], database=self.db)
        review = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=6)
        review.review(execution, review_context(self.db.work, execution, record.staged_proposal), record.staged_proposal)
        packet = json.loads(model.requests[0][1]["content"])
        self.assertIn("核对触发", packet["hidden_roll_disclosure"][0])
        self.assertIn("ex_psychology", packet["hidden_roll_disclosure"][0])

    def test_public_cancellation_cannot_be_replaced_by_identical_dark_roll(self):
        execution = self.room(hidden=True)
        rng = SequenceRandom()
        runner, model = self.director(rng, [
            call("check", {"goal":"公开判断", "attribute":"intelligence"}, "request"),
            call("hidden_check", {"rule":"protocol_hidden"}, "try-dark"),
            call("propose_turn", {"action":"停下", "reply":"你暂且停下。"}, "finish"),
        ])
        self.assertEqual(runner.run(execution).status, "waiting_input")
        self.answer(execution, "cancel")
        self.assertEqual(runner.run(self.claim(execution)).status, "draft_ready")
        self.assertEqual(rng.calls, 0)
        self.assertIn("check_plan_already_bound_to_public_confirmation", model.requests[-1][-1]["content"])

    def test_combat_asks_attack_and_defense_separately_and_rolls_damage(self):
        execution = self.room()
        rng = SequenceRandom(2, 1, 0, 7, 2)

        class Finish:
            for_messages = staticmethod(self.finish)

        runner, model = self.director(rng, [
            call("load_skill", {"name":"combat-sanity"}, "load"),
            call("run_skill_action", {"action": "combat_check", "arguments": {
                "goal":"验证交锋", "kind":"combat_exchange", "target":"test_duel", "response":"dodge"}}, "attack"), Finish(),
        ], version=11)
        self.assertEqual(runner.run(execution).status, "waiting_input")
        self.assertIn("攻击检定", self.read(execution)["pending"]["prompt"])
        self.answer(execution, "confirm")
        self.assertEqual(runner.run(self.claim(execution)).status, "waiting_input")
        view = self.read(execution)
        self.assertIn("闪避检定", view["pending"]["prompt"])
        self.assertEqual([roll["value"] for roll in view["public_rolls"]], [12])
        self.answer(execution, "confirm")
        record = runner.run(self.claim(execution))
        self.assertEqual((record.status, rng.calls, model.calls), ("draft_ready", 5, 3))
        self.assertEqual([roll["value"] for roll in self.read(execution)["public_rolls"]], [12, 70, 3])
        with self.db.work() as work:
            check, = work.checks.for_turn(execution.claim.session_id, execution.claim.turn_id)
            self.assertEqual(check.outcome.related_rolls["damage"].value, 3)

    def test_strict_rule_service_rejects_direct_unapproved_roll(self):
        execution = self.room()
        rng = SequenceRandom()
        service = CheckService(self.db.work, random_below=rng, require_protocol=True)
        with self.db.work() as work:
            turn = work.turns.get(execution.claim.session_id, execution.claim.turn_id)
        with self.assertRaises(CheckConflict):
            service.resolve(turn.session_id, turn.turn_id, execution_id=turn.execution_id,
                expected_revision=turn.revision, request=CheckRequest(action_id="unsafe",
                    plan={"kind":"dice", "expression":"1d6"}))
        self.assertEqual(rng.calls, 0)
