import json
import unittest
from unittest.mock import patch

from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.settlement import ReviewRejected, ReviewRequired, SettlementConflict
from src_test.domain.game.turns import ConfirmationReply, TurnConflict
from src_test.service.check_service import CheckService
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner, work_id
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.job_service import JobExecution, JobService
from src_test.service.turn_service import TurnService
from tests.check_fixtures import SequenceRandom
from tests.director_fixtures import ScriptedDirectorModel, draft_data, seed_director
from tests.fakes_runtime import MemoryDatabase, MemoryWork
from tests.settlement_fixtures import TestReviewer, occurrence, revision


def call(name, arguments, key="call-1"):
    return {"tool_calls":[{"id":key,"name":name,"arguments":arguments}]}


def final(data=None):return {"content":json.dumps(data or draft_data(),ensure_ascii=False)}


def calculation(key="roll",plan=None):
    return {"action_key":key,"plan":plan or {"kind":"dice","expression":"1d6"}}


class DirectorActionsTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.owner,self.player,self.other,self.execution=seed_director(self.db)
        self.rng=SequenceRandom(3)
        self.actions=DirectorActions(self.db.work,checks=CheckService(self.db.work,random_below=self.rng))

    def run_model(self, replies, **kwargs):
        model=ScriptedDirectorModel(replies,database=self.db)
        result=DirectorRunner(self.db.work,model,actions=self.actions,**kwargs).run(self.execution)
        return result,model

    def record(self):
        with self.db.work() as w:return w.states.get("room-a","director",work_id(self.execution.claim.turn_id)).payload

    def resume(self, decision):
        with self.db.work() as w:
            request=w.turns.get("room-a",self.execution.claim.turn_id).pending_request_id
        TurnService(self.db.work).respond(self.player,"room-a",self.execution.claim.turn_id,
            ConfirmationReply(request_id=request,expected_state_version=2,decision=decision))
        jobs=JobService(self.db.work)
        self.execution=JobExecution(jobs,jobs.claim("room-a",self.execution.claim.job_id,worker_id="resumed",ttl_seconds=900))

    def test_saved_check_and_same_key_reuse_before_any_world_change(self):
        result,model=self.run_model([call("calculate_check",calculation()),
            call("calculate_check",calculation(),"call-2"),final()])
        self.assertEqual(result.status,"draft_ready")
        self.assertEqual(self.rng.calls,1)
        first=json.loads(model.requests[1][-1]["content"])["result"]["calculation"]
        second=json.loads(model.requests[2][-1]["content"])["result"]["calculation"]
        self.assertEqual(first,second)
        self.assertNotEqual(first["request"]["action_id"],"roll")
        with self.db.work() as w:
            self.assertEqual(len(w.checks.for_turn("room-a",result.turn_id)),1)
            self.assertEqual(w.sessions.get("room-a").state_version,2)
            self.assertEqual(len(w.events.list("room-a")),1)

    def test_same_key_cannot_change_plan_or_select_its_own_result(self):
        result,model=self.run_model([call("calculate_check",calculation()),
            call("calculate_check",calculation(plan={"kind":"dice","expression":"1d8"}),"call-2"),
            call("calculate_check",{**calculation("other"),"outcome":{"value":1}},"call-3"),final()])
        self.assertEqual(self.rng.calls,1)
        self.assertIn("action_key_already_bound",model.requests[2][-1]["content"])
        self.assertIn("rejected",model.requests[3][-1]["content"])

    def test_confirmation_pause_resume_and_resource_settlement_once(self):
        args=calculation("spend",{"kind":"magic_spend","points":2})
        paused,_=self.run_model([call("request_check_confirmation",args)])
        self.assertEqual((paused.status,paused.reserved_calls),("waiting_input",1))
        with self.db.work() as w:
            self.assertFalse(w.checks.for_turn("room-a",paused.turn_id))
            request=w.confirmations.for_turn("room-a",paused.turn_id)[0]
            self.assertEqual(request.public_prompt,"是否消耗 2 点魔法值？")
            self.assertEqual(w.jobs.get("room-a",self.execution.claim.job_id).status,"waiting")
            from src_test.service.harness.runtime_budget import policy_id
            self.assertIsNotNone(w.states.get("room-a","director",policy_id(paused.turn_id)).payload["paused_at"])
        self.resume("confirm")
        with self.db.work() as w:
            self.assertIsNone(w.states.get("room-a","director",policy_id(paused.turn_id)).payload["paused_at"])
        result,model=self.run_model([call("calculate_check",args,"calc-1"),
            call("propose_settlement",{},"stage-1"),final()], enable_progress_skill=True)
        self.assertEqual(result.reserved_calls,4)
        self.assertEqual(result.profile, paused.profile)
        self.assertNotIn("轻量进度判断", model.requests[0][0]["content"])
        self.assertIn("harness_action_bindings_not_history",json.dumps(model.requests[0]))
        reviewer=TestReviewer(self.db)
        submit=DirectorSettlement(self.db.work,reviewer=reviewer)
        first=submit.submit(self.execution);second=submit.submit(self.execution)
        self.assertEqual(first,second)
        self.assertEqual(reviewer.calls,1)
        with self.db.work() as w:
            self.assertEqual(w.states.get("room-a","character","actor-a").payload["current"]["sheet"]["vitals"]["magic_points"],6)
            self.assertEqual(w.sessions.get("room-a").state_version,3)
            self.assertEqual(w.turns.get("room-a",result.turn_id).status,"completed")
            self.assertTrue(w.checks.for_turn("room-a",result.turn_id)[0].applied_state_version)

    def test_cancel_does_not_calculate_or_implicitly_succeed(self):
        args=calculation()
        self.run_model([call("request_check_confirmation",args)])
        self.resume("cancel")
        result,model=self.run_model([call("calculate_check",args,"calc-1"),final()])
        self.assertEqual(result.status,"draft_ready")
        self.assertIn("rejected",model.requests[1][-1]["content"])
        self.assertEqual(self.rng.calls,0)
        with self.db.work() as w:self.assertFalse(w.checks.for_turn("room-a",result.turn_id))

    def test_semantic_resume_binds_choice_before_sending_it_to_model(self):
        args = calculation("opening_question", {"kind":"percentile", "field":{"kind":"skill", "key":"charm"}})
        paused,_ = self.run_model([call("request_check_confirmation", args)], semantic_view=True)
        self.assertEqual(paused.status, "waiting_input")
        self.resume("cancel")
        result,model = self.run_model([call("calculate_check", args, "blocked"), final()], semantic_view=True)
        request = json.loads(model.requests[0][1]["content"])
        self.assertIn("普通魅惑检定已取消，未执行该次计算。", request["runtime_confirmed"])
        self.assertNotIn("check_plan_hash", model.requests[0][1]["content"])
        self.assertNotIn("confirmed_check_arguments_by_action_key", request["references"])
        self.assertIn("rejected", model.requests[1][-1]["content"])
        self.assertEqual(self.rng.calls, 0)
        self.assertEqual(result.profile, paused.profile)

    def test_semantic_resume_keeps_saved_v1_profile(self):
        args = calculation()
        paused,_ = self.run_model([call("request_check_confirmation", args)],
                                  enable_progress_skill=True, semantic_view=True, semantic_version=1)
        self.resume("cancel")
        result,model = self.run_model([final()], enable_progress_skill=True, semantic_view=True)
        self.assertEqual(result.profile, paused.profile)
        self.assertIn("harness_action_bindings_not_history", json.dumps(model.requests[0]))

    def test_model_role_read_is_single_field_and_roll_uses_current_sheet(self):
        self.rng = SequenceRandom(3, 3)
        self.actions = DirectorActions(self.db.work, checks=CheckService(self.db.work, random_below=self.rng))
        queries = [
            {"collection":"character", "record_id":"actor-a", "field_path":["current", "sheet", "skills"]},
            {"collection":"investigator_value", "field_kind":"skill", "key":"skill_001"},
            {"collection":"investigator_value", "field_kind":"attribute", "key":"strength", "minimum":50},
            {"collection":"investigator_value", "field_kind":"skill", "key":"skill_001", "record_id":"actor-b"},
            {"collection":"gameplay", "record_id":"current"},
        ]
        batch = {"tool_calls":[call("runtime_record", query, f"read-{i}")["tool_calls"][0]
                               for i, query in enumerate(queries)]}
        model = ScriptedDirectorModel([batch,
            call("calculate_check", calculation("strength", {"kind":"percentile",
                "field":{"kind":"attribute", "key":"strength"}}), "roll"), final()], database=self.db)
        runner = DirectorRunner(self.db.work, model, actions=self.actions, semantic_view=True)
        spec = next(tool for tool in runner.tools if tool["name"] == "runtime_record")
        self.assertNotIn('"character"', json.dumps(spec["parameters"]))
        result = runner.run(self.execution)
        self.assertEqual(result.status, "draft_ready")
        results = [json.loads(message["content"]) for message in model.requests[1] if message["role"] == "tool"]
        self.assertEqual(results[0]["code"], "investigator_sheet_not_available")
        self.assertEqual(results[1]["result"]["data"]["text"], "当前调查员的 skill_001 为 40。")
        self.assertEqual(results[2]["result"]["data"]["text"], "当前调查员的 strength 达到 50。")
        self.assertEqual(results[3]["code"], "invalid_tool_arguments")
        self.assertEqual(results[4]["code"], "room_gameplay_not_enabled")
        with self.db.work() as work:
            self.assertEqual(work.checks.for_turn("room-a", result.turn_id)[0].outcome.target, 55)
        self.assertEqual(self.rng.calls, 2)

    def test_latest_view_protects_character_reads_when_resuming_v2(self):
        args = calculation()
        paused,_ = self.run_model([call("request_check_confirmation", args)], semantic_view=True, semantic_version=2)
        self.resume("cancel")
        result,model = self.run_model([call("runtime_record", {"collection":"character", "record_id":"actor-a"}),
                                       final()], semantic_view=True)
        self.assertEqual(result.profile, paused.profile)
        self.assertIn("investigator_sheet_not_available", model.requests[1][-1]["content"])

    def test_confirmation_timeout_excludes_wait_without_creating_consent(self):
        from src_test.service.harness.runtime_budget import policy_id
        paused,_=self.run_model([call("request_check_confirmation",calculation())])
        with self.db.work() as work:
            request=work.confirmations.for_turn("room-a",paused.turn_id)[0]
            old=work.states.get("room-a","director",policy_id(paused.turn_id)).payload
        now=request.expires_at+5000
        self.db.clock=lambda:now
        claim=JobService(self.db.work).claim("room-a",self.execution.claim.job_id,worker_id="timeout-recovery",ttl_seconds=900)
        self.assertIsNotNone(claim)
        with self.db.work() as work:
            policy=work.states.get("room-a","director",policy_id(paused.turn_id)).payload
            self.assertIsNone(policy["paused_at"])
            self.assertEqual(policy["paused_seconds"],now-old["paused_at"])
            self.assertGreater(policy["expires_at"],now)
            self.assertIsNone(work.confirmations.get("room-a",request.request_id).decision)
            self.assertFalse(work.checks.for_turn("room-a",paused.turn_id))

    def test_model_cannot_put_private_text_in_confirmation_prompt(self):
        result,model=self.run_model([call("request_check_confirmation",{**calculation(),"public_prompt":"private GM text"}),final()])
        self.assertIn("rejected",model.requests[1][-1]["content"])
        with self.db.work() as w:self.assertFalse(w.confirmations.for_turn("room-a",result.turn_id))

    def test_proposal_maps_aliases_preserves_category_and_requires_review(self):
        intent={"steps":[occurrence("claim",None,category="npc_statement"),
            {"kind":"grant_knowledge","value":{"knowledge_id":"known","source_event_id":"claim",
                "disclosed_text":"只披露人物的说法。","character_ids":["actor-a"]}}],
            "disclosures":[{"text":"人物如此声称。","character_ids":["actor-a"],"source_event_ids":["claim"]}]}
        result,_=self.run_model([call("propose_settlement",intent),final()])
        event_id=result.staged_proposal.steps[0].value.event_id
        self.assertNotEqual(event_id,"claim")
        self.assertEqual(result.staged_proposal.steps[1].value.source_event_id,event_id)
        self.assertEqual(result.staged_proposal.disclosures[0].source_event_ids,(event_id,))
        with self.assertRaises(ReviewRequired):DirectorSettlement(self.db.work).submit(self.execution)
        with self.db.work() as w:self.assertEqual(len(w.events.list("room-a")),1)
        receipt=DirectorSettlement(self.db.work,reviewer=TestReviewer(self.db)).submit(self.execution)
        with self.db.work() as w:
            row=w.events.get("room-a",event_id)
            self.assertEqual(row.category,"npc_statement")
            grant=w.states.get("room-a","knowledge",receipt.proposal.steps[1].value.knowledge_id)
            self.assertEqual(grant.payload["category"],"npc_statement")

    def test_explicit_phase_request_and_critical_order(self):
        data=draft_data();data["assessment"].update(assessment="propose_transition",suggested_phase_id="phase_b")
        result, model = self.run_model([
            call("load_skill", {"name": "critical_progress_check"}, "skill-1"),
            call("propose_settlement", {"steps": [occurrence("done"), revision("next", "phase_b", "done")]}),
            final(data),
        ], enable_progress_skill=True)
        self.assertNotIn("# 关键阶段推进核对", model.requests[0][0]["content"])
        skill = json.loads(model.requests[1][-1]["content"])["result"]
        self.assertEqual(skill["material_kind"], "director_skill_instructions")
        self.assertIn("# 关键阶段推进核对", skill["instructions"])
        self.assertIsNotNone(result.staged_proposal)
        with self.db.work() as w:self.assertEqual(w.states.get("room-a","progress","current").payload["confirmed_phase_id"],"phase_a")
        with self.assertRaises(ReviewRequired):
            DirectorSettlement(self.db.work).submit(self.execution)
        DirectorSettlement(self.db.work,reviewer=TestReviewer(self.db)).submit(self.execution)
        with self.db.work() as w:self.assertEqual(w.states.get("room-a","progress","current").payload["confirmed_phase_id"],"phase_b")

    def test_skill_loading_is_scoped_and_cannot_bypass_phase_order(self):
        result, model = self.run_model([
            call("load_skill", {"name": "../director_actions.md"}, "unknown-skill"),
            call("load_skill", {"name": "critical_progress_check"}, "valid-skill"),
            call("propose_settlement", {"steps": [occurrence("done"), revision("next", "phase_c", "done")]}),
            final(),
        ], enable_progress_skill=True)
        self.assertIsNone(result.staged_proposal)
        self.assertIn("invalid_tool_arguments", model.requests[1][-1]["content"])
        self.assertIn("missing_phase_predecessor", model.requests[3][-1]["content"])
        with self.db.work() as work:
            progress = work.states.get("room-a", "progress", "current")
            self.assertEqual(progress.payload["confirmed_phase_id"], "phase_a")

    def test_phase_jump_and_forward_references_are_rejected_before_staging(self):
        early={"kind":"update_world","elapsed_minutes":1,"evidence":[{"kind":"game_event","id":"later"}]}
        result,model=self.run_model([call("propose_settlement",{"steps":[occurrence("future","event_b")]}),
            call("propose_settlement",{"steps":[early,occurrence("later")]},"call-2"),final()])
        self.assertIsNone(result.staged_proposal)
        self.assertIn("rejected",model.requests[1][-1]["content"])
        self.assertIn("rejected",model.requests[2][-1]["content"])

    def test_source_ids_and_existing_occurrence_ids_must_have_been_read(self):
        bad=occurrence("new",None,evidence=[{"kind":"source_excerpt","id":"not-read"}])
        result,model=self.run_model([call("propose_settlement",{"steps":[bad]}),final()])
        self.assertIsNone(result.staged_proposal)
        self.assertIn("evidence_reference_not_read",model.requests[1][-1]["content"])

    def test_new_calculation_invalidates_old_stage_and_includes_every_result(self):
        result,_=self.run_model([call("propose_settlement",{}),call("calculate_check",calculation(),"calc-1"),final()])
        self.assertIsNone(result.staged_proposal)
        with self.assertRaises(SettlementConflict):DirectorSettlement(self.db.work,reviewer=TestReviewer()).submit(self.execution)

    def test_proposal_cannot_discard_checks_or_let_model_set_room_version(self):
        result,model=self.run_model([call("calculate_check",calculation()),
            call("propose_settlement",{"check_ids":[]},"bad-stage"),
            call("propose_settlement",{},"good-stage"),final()])
        self.assertIn("rejected",model.requests[2][-1]["content"])
        self.assertEqual(len(result.staged_proposal.check_ids),1)

    def test_review_reject_does_not_commit_staged_facts(self):
        self.run_model([call("propose_settlement",{"steps":[occurrence("new")]}),final()])
        with self.assertRaises(ReviewRejected):
            DirectorSettlement(self.db.work,reviewer=TestReviewer(self.db,verdict="reject")).submit(self.execution)
        with self.db.work() as w:self.assertEqual((w.sessions.get("room-a").state_version,len(w.events.list("room-a"))),(2,1))

    def test_final_phase_assessment_must_match_staged_request(self):
        from src_test.domain.game.director import DirectorLimits
        result,_=self.run_model([call("propose_settlement",{"steps":[occurrence("done"),revision("next","phase_b","done")]}),final()],
            limits=DirectorLimits(max_revisions=0))
        self.assertEqual(result.status,"exhausted")
        self.assertIn("staged_proposal.phase_assessment_mismatch",result.validation_paths)
        with self.assertRaises(SettlementConflict):DirectorSettlement(self.db.work,reviewer=TestReviewer()).submit(self.execution)

    def test_takeover_keeps_check_identity_and_does_not_roll_again(self):
        with self.assertRaises(RuntimeError):self.run_model([call("calculate_check",calculation()),RuntimeError("process lost")])
        expires=self.execution.claim.lease_until
        self.db.clock=lambda:expires
        jobs=JobService(self.db.work)
        self.execution=JobExecution(jobs,jobs.claim("room-a",self.execution.claim.job_id,worker_id="takeover",ttl_seconds=900))
        result,model=self.run_model([call("calculate_check",calculation(),"calc-2"),call("propose_settlement",{},"stage-2"),final()])
        self.assertEqual((result.status,self.rng.calls,result.reserved_calls),("draft_ready",1,5))
        self.assertEqual(len(result.staged_proposal.check_ids),1)

    def test_expiring_during_calculation_rolls_back_result_and_binding(self):
        def expire(maximum):self.db.clock=lambda:10**12;return 0
        self.actions=DirectorActions(self.db.work,checks=CheckService(self.db.work,random_below=expire))
        with self.assertRaises(TurnConflict):self.run_model([call("calculate_check",calculation())])
        with self.db.work() as w:self.assertFalse(w.checks.for_turn("room-a",self.execution.claim.turn_id))
        self.assertFalse(self.record()["action_bindings"])

    def test_arbitrary_sql_or_writable_parameters_are_not_tools(self):
        result,model=self.run_model([call("execute_sql",{"sql":"UPDATE sessions"}),
            call("calculate_check",{**calculation(),"session_id":"room-b"},"call-2"),final()])
        self.assertEqual(self.rng.calls,0)
        self.assertIn("rejected",model.requests[1][-1]["content"])
        self.assertIn("rejected",model.requests[2][-1]["content"])

    def test_check_and_harness_receipt_roll_back_together_before_result_is_exposed(self):
        original=MemoryWork._state
        def failing(work, room, namespace, entity, payload, **kwargs):
            if namespace=="director" and payload.get("action_bindings"):
                raise RuntimeError("simulated work-row write failure")
            return original(work,room,namespace,entity,payload,**kwargs)
        with patch.object(MemoryWork,"_state",failing),self.assertRaises(RuntimeError):
            self.run_model([call("calculate_check",calculation())])
        with self.db.work() as work:
            self.assertFalse(work.checks.for_turn("room-a",self.execution.claim.turn_id))
        self.assertFalse(self.record()["action_bindings"])

    def test_confirmation_pause_and_work_receipt_roll_back_together(self):
        original=MemoryWork._state
        def failing(work, room, namespace, entity, payload, **kwargs):
            if namespace=="director" and payload.get("status")=="waiting_input":
                raise RuntimeError("simulated confirmation work-row failure")
            return original(work,room,namespace,entity,payload,**kwargs)
        with patch.object(MemoryWork,"_state",failing),self.assertRaises(RuntimeError):
            self.run_model([call("request_check_confirmation",calculation())])
        with self.db.work() as work:
            self.assertFalse(work.confirmations.for_turn("room-a",self.execution.claim.turn_id))
            self.assertEqual(work.turns.get("room-a",self.execution.claim.turn_id).status,"processing")
            self.assertEqual(work.jobs.get("room-a",self.execution.claim.job_id).status,"running")

    def test_retrieving_same_saved_check_does_not_invalidate_prepared_proposal(self):
        result,_=self.run_model([call("calculate_check",calculation()),call("propose_settlement",{},"stage-1"),
            call("calculate_check",calculation(),"calc-2"),final()])
        self.assertEqual(self.rng.calls,1)
        self.assertIsNotNone(result.staged_proposal)

    def test_expired_execution_cannot_submit_prepared_candidate(self):
        self.run_model([call("propose_settlement",{"steps":[occurrence("new")]}),final()])
        self.db.clock=lambda:10**12
        with self.assertRaises(JobConflict):DirectorSettlement(self.db.work,reviewer=TestReviewer()).submit(self.execution)
        with self.db.work() as work:self.assertEqual(len(work.events.list("room-a")),1)
