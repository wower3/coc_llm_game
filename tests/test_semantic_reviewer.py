import json
import unittest
from unittest.mock import patch

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.review import ReviewBusy,ReviewConflict,ReviewLimits,ReviewUnavailable,ReviewWork
from src_test.domain.game.settlement import ReviewRejected
from src_test.service.harness.director_actions import DirectorActions
from history.harness.director_runner import DirectorRunner
from src_test.service.harness.director_settlement import DirectorSettlement
from src_test.service.harness.reviewed_director import ReviewedDirector
from history.harness.semantic_reviewer import SemanticReviewer,review_work_id
from src_test.service.job_service import JobExecution,JobService
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel,draft_data,seed_director
from tests.fakes_runtime import MemoryDatabase,MemoryWork
from tests.review_fixtures import review_context,review_reply,stage_director
from tests.test_director_actions import call,final


class SemanticReviewTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.owner,self.player,_,self.execution=seed_director(self.db)
        self.director,self.director_model,self.candidate=stage_director(self.db,self.execution)
        self.proposal=self.candidate.staged_proposal
        self.context=review_context(self.db.work,self.execution,self.proposal)

    def reviewer(self,replies,*,limits=None,hook=None):
        model=ScriptedDirectorModel(replies,database=self.db,hook=hook)
        return SemanticReviewer(self.db.work,model,limits=limits),model

    def record(self):
        with self.db.work() as work:
            return ReviewWork.model_validate(work.states.get("room-a","director",review_work_id(self.context.turn.turn_id)).payload)

    def test_approval_binds_entire_context_and_is_cached_without_another_model_call(self):
        reviewer,model=self.reviewer([review_reply()])
        first=reviewer.review(self.execution,self.context,self.proposal)
        again=SemanticReviewer(self.db.work,model).review(self.execution,self.context,self.proposal)
        self.assertEqual(first,again)
        self.assertEqual(first.decision.request_hash,self.context.request_hash)
        self.assertEqual(model.calls,1)
        with self.db.work() as work:
            self.assertEqual(work.sessions.get("room-a").state_version,2)
            self.assertEqual(len(work.events.list("room-a")),1)

    def test_review_projection_excludes_director_scratch_and_old_review_results(self):
        reviewer,model=self.reviewer([review_reply()])
        reviewer.review(self.execution,self.context,self.proposal)
        messages=json.dumps(model.requests[0],ensure_ascii=False)
        self.assertIn("unapproved_settlement",messages)
        self.assertIn("verified_rule_profile",messages)
        self.assertNotIn("director-work-1",messages)
        self.assertNotIn("semantic-review-1",messages)
        self.assertNotIn("test-only-director-profile",messages)

    def test_query_reads_sources_but_write_tools_are_unavailable(self):
        reviewer,model=self.reviewer([call("calculate_check",{"action_key":"fake","plan":{"kind":"dice","expression":"1d6"}}),
            call("scenario_excerpt",{"excerpt_id":"quote"},"read-1"),review_reply()])
        result=reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(result.result.verdict,"approve")
        self.assertIn("rejected",model.requests[1][-1]["content"])
        with self.db.work() as work:self.assertFalse(work.checks.for_turn("room-a",self.context.turn.turn_id))

    def test_evidence_reviewer_supplies_cited_text_and_never_runs_unmounted_tools(self):
        class ToolFreeModel(ScriptedDirectorModel):
            def respond(self, messages, tools):
                if tools:
                    raise AssertionError("review unexpectedly mounted tools")
                return super().respond(messages, tools)

        approve = {"content": json.dumps({"verdict": "approve", "summary": "证据与提案相符。", "evidence": ["quote"]})}
        model = ToolFreeModel([call("scenario_excerpt", {"excerpt_id": "quote"}), approve], database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=8)
        with patch("history.harness.semantic_reviewer.invoke_model_read") as read:
            result = reviewer.review(self.execution, self.context, self.proposal)
            read.assert_not_called()
        self.assertEqual(result.result.evidence[0].id, "quote")
        text = model.requests[0][1]["content"]
        self.assertEqual([line[3:] for line in text.splitlines() if line.startswith("## ")],
            ["已确认状态与受众已知", "玩家本轮原话", "本轮可直接引用的材料", "导演拟结算步骤", "导演拟发正文（全文）", "本版申请战斗"])
        self.assertIn("## 本版申请战斗\n否", text)
        self.assertIn(self.context.scenario.definition.excerpts[0].text, text)
        self.assertIn("候选中可披露的信息。", text)
        self.assertNotIn("test-only-private-keeper-material", text)
        self.assertIn("review.tool_not_mounted", model.requests[1][-1]["content"])
        self.assertEqual(self.record().tool_calls, 0)

    def test_evidence_reviewer_requests_director_revision_for_missing_rule(self):
        revised = {"steps": [{"kind": "record_occurrence", "value": {"event_id": "talk", "category": "npc_statement",
            "description": "修订后的普通交互。", "evidence": [{"kind": "source_excerpt", "id": "quote"}]}}],
            "disclosures": [{"text": "修订后的公开内容。", "character_ids": ["actor-a"], "source_event_ids": ["talk"]}]}
        self.director_model.replies.extend([call("propose_settlement", revised, "stage-evidence"), final()])
        model = ScriptedDirectorModel([{"content": json.dumps({
            "verdict": "revise", "summary": "缺少规则依据。", "issues": [{"category": "rule_basis", "target": "F1.依据",
                "explanation": "当前证据缺少进入条件。", "revision_hint": "补充进入条件的原文，或调整提案。"}]})},
            {"content": json.dumps({"verdict": "approve", "summary": "已核对修订。", "evidence": ["quote"]})}],
            database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=8)
        result = ReviewedDirector(self.db.work, self.director, reviewer).run(self.execution)
        self.assertEqual(result.status, "completed")
        self.assertEqual(model.calls, 2)
        self.assertIn("进入条件", self.director_model.requests[2][-1]["content"])
        self.assertIn("修订后的公开内容。", model.requests[1][1]["content"])
        self.assertEqual(self.record().tool_calls, 0)

    def test_grouped_review_appends_revision_without_resending_evidence(self):
        revised = {"steps": [{"kind": "record_occurrence", "value": {"event_id": "talk", "category": "npc_statement",
            "description": "修订后的普通交互。", "evidence": [{"kind": "source_excerpt", "id": "quote"}]}}],
            "disclosures": [{"text": "修订后的公开内容。", "character_ids": ["actor-a"], "source_event_ids": ["talk"]}]}
        self.director_model.replies.extend([call("propose_settlement", revised, "stage-grouped"), final()])
        model = ScriptedDirectorModel([{"content": json.dumps({
            "verdict": "revise", "summary": "核对规则。", "evidence": ["F1.1", "玩家原话：希望继续查看。"], "issues": [{"category": "rule_basis",
                "target": "F1.1.依据", "explanation": "候选需要改写。", "revision_hint": "调整描述。", "evidence": ["F1.1"]}]})},
            {"content": json.dumps({"verdict": "approve", "summary": "已核对修订。", "evidence": ["quote"]})}],
            database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=9)
        result = ReviewedDirector(self.db.work, self.director, reviewer).run(self.execution)
        self.assertEqual(result.status, "completed")
        first, second = model.requests
        self.assertEqual(second[:2], first)
        self.assertEqual([item["role"] for item in second], ["system", "user", "assistant", "user"])
        self.assertIn("F1.1.依据｜候选需要改写。", second[-2]["content"])
        self.assertNotIn("revision_hint", second[-2]["content"])
        self.assertNotIn("依据：F1.1", second[-2]["content"])
        latest = second[-1]["content"]
        self.assertIn("第 2 版", latest)
        self.assertIn("本版可引用：quote", latest)
        self.assertNotIn("[quote] 同版原文摘录", latest)
        self.assertIn("修订后的公开内容。", latest)
        self.assertNotIn("对上次意见的回应", latest)
        self.assertEqual(latest.count("F1 本轮拟结算"), 1)
        self.assertEqual(latest.count("P1 受众"), 1)
        self.assertIsNone(self.record().continuation)

    def test_grouped_review_will_not_accept_evidence_removed_from_the_current_revision(self):
        text = "你打算怎样继续？"
        self.director_model.replies.extend([call("propose_reply", {"text": text}, "plain-revision"), final()])
        model = ScriptedDirectorModel([{"content": json.dumps({
            "verdict": "revise", "summary": "请只回应当轮原话。", "evidence": ["quote"],
            "issues": [{"category": "disclosure_support", "target": "P1", "explanation": "候选依据不足。",
                        "revision_hint": "改成开放式询问。"}]})},
            {"content": json.dumps({"verdict": "approve", "summary": "引用前版。", "evidence": ["quote"]})},
            {"content": json.dumps({"verdict": "approve", "summary": "只回应玩家原话。"})}],
            database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=9)
        result = ReviewedDirector(self.db.work, self.director, reviewer).run(self.execution)
        self.assertEqual(result.status, "completed")
        self.assertIn("[quote] 同版原文摘录", model.requests[1][1]["content"])
        self.assertIn("本版可引用：仅有本轮语境", model.requests[1][-1]["content"])
        self.assertIn(text, model.requests[1][-1]["content"])
        self.assertIn("review.evidence.not_provided_or_ambiguous", model.requests[2][-1]["content"])
        self.assertEqual(self.record().results[-1].result.evidence, ())

    def test_single_review_note_goes_to_director_and_next_review_once_each(self):
        note = "F1 和 P1 都提到了未经证实的人物，请补齐原文或同时调整结算与正文。"
        self.director_model.replies.extend([call("propose_settlement", {
            "steps": [{"kind": "record_occurrence", "value": {"event_id": "fixed", "category": "observation",
                "description": "已核对的观察。", "evidence": [{"kind": "source_excerpt", "id": "quote"}]}}],
            "disclosures": [{"text": "只描述眼前所见。", "character_ids": ["actor-a"], "source_event_ids": ["fixed"]}],
        }, "new-candidate"), final()])
        model = ScriptedDirectorModel([
            {"content": json.dumps({"verdict": "revise", "feedback": note, "evidence": ["模型多写的说明"]})},
            {"content": json.dumps({"verdict": "approve", "summary": "本版可通过。", "evidence": ["quote"]})},
        ], database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=12)
        outcome = ReviewedDirector(self.db.work, self.director, reviewer).run(self.execution)

        self.assertEqual(outcome.status, "completed")
        self.assertEqual(model.calls, 2)
        self.assertEqual(self.record().format_revisions, 0)
        self.assertEqual(self.record().results[0].result.model_dump(), {"verdict": "revise", "feedback": note})
        self.assertEqual(self.director_model.requests[2][-1]["content"].count(note), 1)
        first, second = model.requests
        self.assertEqual(second[:2], first)
        self.assertEqual(second[-2]["role"], "assistant")
        self.assertEqual(second[-2]["content"].count(note), 1)
        self.assertIn("只描述眼前所见。", second[-1]["content"])
        self.assertNotIn(note, second[-1]["content"])

    def test_single_review_still_rejects_unread_and_missing_approval_evidence(self):
        def make_approval(**fields):
            return {"content": json.dumps({"verdict": "approve", "summary": "可通过。", **fields})}

        model = ScriptedDirectorModel(
            [make_approval(evidence=["invented"]), make_approval(), make_approval(evidence=["quote"])],
            database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, limits=ReviewLimits(max_format_revisions=2),
                                    semantic_view=True, semantic_version=12)
        result = reviewer.review(self.execution, self.context, self.proposal)
        self.assertEqual(result.result.verdict, "approve")
        self.assertIn("review.evidence.not_provided_or_ambiguous", model.requests[1][-1]["content"])
        self.assertIn("review.approval.requires_grounding", model.requests[2][-1]["content"])
        self.assertEqual(self.record().format_revisions, 2)

    def test_single_feedback_reviewer_accepts_persisted_v11_result(self):
        reply = {"content": json.dumps({"verdict": "approve", "summary": "已核对。", "evidence": ["quote"]})}
        model = ScriptedDirectorModel([reply], database=self.db)
        previous = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=11)
        current = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=12)
        self.assertTrue(current.accepts_profile(previous.profile))
        self.assertEqual(current.pre_single_feedback_profile, previous.profile)
        saved = previous.review(self.execution, self.context, self.proposal)
        self.assertEqual(current.review(self.execution, self.context, self.proposal), saved)
        self.assertEqual(model.calls, 1)

    def test_approval_summary_allows_settlement_without_reviewer_evidence(self):
        reply = {"content": json.dumps({"verdict": "approve", "summary": "所给材料支持拟结算。"})}
        model = ScriptedDirectorModel([reply], database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=13)
        outcome = ReviewedDirector(self.db.work, self.director, reviewer).run(self.execution)

        self.assertEqual(outcome.status, "completed")
        self.assertEqual(model.calls, 1)
        record = self.record()
        self.assertEqual(record.format_revisions, 0)
        self.assertEqual(record.results[0].result.evidence, ())
        self.assertEqual(record.results[0].decision.request_hash, self.context.request_hash)
        packet = model.requests[0][1]["content"]
        self.assertIn("[quote] 同版原文摘录", packet)
        fields = reviewer.schema["$defs"]["ReviewApprovalSummary"]["properties"]
        self.assertEqual(set(fields), {"verdict", "summary"})

    def test_approval_summary_ignores_an_echoed_evidence_field(self):
        reply = {"content": json.dumps({"verdict": "approve", "summary": "所给材料支持拟结算。",
                                        "evidence": ["an-unavailable-ref"]})}
        model = ScriptedDirectorModel([reply], database=self.db)
        reviewer = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=13)
        result = reviewer.review(self.execution, self.context, self.proposal)
        self.assertEqual(result.result.verdict, "approve")
        self.assertEqual(result.result.evidence, ())
        self.assertEqual(self.record().format_revisions, 0)
        self.assertEqual(model.calls, 1)

    def test_approval_summary_reviewer_accepts_persisted_v12_result(self):
        reply = {"content": json.dumps({"verdict": "approve", "summary": "已核对。", "evidence": ["quote"]})}
        model = ScriptedDirectorModel([reply], database=self.db)
        previous = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=12)
        current = SemanticReviewer(self.db.work, model, semantic_view=True, semantic_version=13)
        self.assertEqual(current.pre_approval_summary_profile, previous.profile)
        saved = previous.review(self.execution, self.context, self.proposal)
        self.assertEqual(current.review(self.execution, self.context, self.proposal), saved)
        self.assertEqual(model.calls, 1)

    def test_unread_references_or_unavailable_paths_require_a_bounded_format_revision(self):
        bad=review_reply("revise",source="invented",path=("not_a_field",))
        reviewer,model=self.reviewer([bad,review_reply()])
        result=reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(result.result.verdict,"approve")
        self.assertIn("not_provided",model.requests[1][-1]["content"])
        self.assertEqual(self.record().format_revisions,1)

    def test_uncertain_is_never_mapped_to_approval_or_auto_revision(self):
        reviewer,model=self.reviewer([review_reply("uncertain",category="rule_basis")])
        workflow=ReviewedDirector(self.db.work,self.director,reviewer)
        result=workflow.run(self.execution)
        self.assertEqual(result.status,"needs_evidence")
        self.assertEqual(model.calls,1)
        self.assertFalse(self.record().applied_feedback_ids)
        with self.db.work() as work:self.assertEqual(work.sessions.get("room-a").state_version,2)

    def test_reject_stops_without_world_changes(self):
        reviewer,_=self.reviewer([review_reply("reject")])
        result=ReviewedDirector(self.db.work,self.director,reviewer).run(self.execution)
        self.assertEqual(result.status,"rejected")
        with self.db.work() as work:self.assertEqual(len(work.events.list("room-a")),1)

    def test_approved_workflow_settles_once_and_reuses_receipt(self):
        reviewer,model=self.reviewer([review_reply()])
        workflow=ReviewedDirector(self.db.work,self.director,reviewer)
        first=workflow.run(self.execution);second=workflow.run(self.execution)
        self.assertEqual(first,second)
        self.assertEqual(model.calls,1)
        with self.db.work() as work:self.assertEqual(work.sessions.get("room-a").state_version,3)

    def test_director_revision_reuses_checks_and_gets_full_fresh_review(self):
        # Keep the same configured model and append replies for a genuinely new proposal.
        intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"talk","category":"npc_statement",
            "description":"修订后的普通交互。","evidence":[{"kind":"source_excerpt","id":"quote"}]}}],
            "disclosures":[{"text":"修订后的安全披露。","character_ids":["actor-a"],"source_event_ids":["talk"]}]}
        self.director_model.replies.extend([call("propose_settlement",intent,"stage-2"),final()])
        reviewer,model=self.reviewer([review_reply("revise"),review_reply()])
        result=ReviewedDirector(self.db.work,self.director,reviewer).run(self.execution)
        self.assertEqual(result.status,"completed")
        self.assertEqual((model.calls,self.director_model.calls),(2,4))
        self.assertEqual(len(self.record().applied_feedback_ids),1)
        self.assertNotIn("候选中可披露的信息",json.dumps(model.requests[1],ensure_ascii=False))
        self.assertIn("review_feedback_not_history",json.dumps(self.director_model.requests[2]))

    def test_identical_proposal_after_revision_does_not_spin_or_rebill(self):
        intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"talk","description":"候选中的普通交互。",
            "category":"npc_statement","evidence":[{"kind":"source_excerpt","id":"quote"}]}}],
            "disclosures":[{"text":"候选中可披露的信息。","character_ids":["actor-a"],"source_event_ids":["talk"]}]}
        self.director_model.replies.extend([call("propose_settlement",intent,"stage-2"),final()])
        reviewer,model=self.reviewer([review_reply("revise")])
        result=ReviewedDirector(self.db.work,self.director,reviewer).run(self.execution)
        self.assertEqual(result.status,"revision_stalled")
        self.assertEqual(model.calls,1)

    def test_semantic_revision_budget_stops_before_another_director_request(self):
        reviewer,model=self.reviewer([review_reply("revise")],limits=ReviewLimits(max_semantic_revisions=0))
        result=ReviewedDirector(self.db.work,self.director,reviewer).run(self.execution)
        self.assertEqual(result.status,"revision_budget")
        self.assertEqual(self.director_model.calls,2)

    def test_failed_connection_does_not_auto_retry_or_store_raw_error(self):
        reviewer,model=self.reviewer([DirectorModelError("private-provider-body",code="provider_timeout")])
        for _ in range(2):
            with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(model.calls,1)
        self.assertNotIn("private-provider-body",self.record().model_dump_json())

    def test_model_and_query_budgets_are_persistent(self):
        reviewer,model=self.reviewer([call("scenario_excerpt",{"excerpt_id":"quote"})],limits=ReviewLimits(max_model_calls=1))
        with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual((model.calls,self.record().reserved_calls),(1,1))
        with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(model.calls,1)

    def test_format_repair_budget_never_turns_invalid_json_into_default_approval(self):
        reviewer,_=self.reviewer([{"content":"not JSON"}],limits=ReviewLimits(max_format_revisions=0))
        with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(self.record().status,"exhausted")

    def test_wire_failure_records_safe_reason_without_increasing_review_budget(self):
        error = DirectorProtocolError("PRIVATE_RESPONSE", stage="assistant_content", reason="invalid_value")
        reviewer, model = self.reviewer([error], limits=ReviewLimits(max_format_revisions=0))
        with self.assertRaises(ReviewUnavailable):
            reviewer.review(self.execution, self.context, self.proposal)
        record = self.record()
        self.assertEqual((record.status, record.reserved_calls, model.calls), ("exhausted", 1, 1))
        self.assertIn(error.trace_code, [trace.code for trace in record.trace])
        self.assertNotIn("PRIVATE_RESPONSE", record.model_dump_json())

    def test_duplicate_tool_ids_stop_without_execution(self):
        reply=call("scenario_excerpt",{"excerpt_id":"quote"});reply["tool_calls"]*=2
        reviewer,_=self.reviewer([reply])
        with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(self.record().tool_calls,0)

    def test_another_handler_cannot_bill_same_active_review(self):
        conflicts=[];reviewer=None
        def compete(*args):
            try:reviewer.review(self.execution,self.context,self.proposal)
            except ReviewBusy:conflicts.append(True)
        reviewer,model=self.reviewer([review_reply()],hook=compete)
        reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(conflicts,[True]);self.assertEqual(model.calls,1)

    def test_expired_review_response_cannot_be_saved(self):
        def expire(*args):self.db.clock=lambda:10**12
        reviewer,_=self.reviewer([review_reply()],hook=expire)
        with self.assertRaises(JobConflict):reviewer.review(self.execution,self.context,self.proposal)
        self.assertFalse(self.record().results)

    def test_revocation_during_review_stops_commit(self):
        def revoke(*args):SessionService(self.db.work).remove_member(self.owner,"room-a",self.player.user_id)
        reviewer,_=self.reviewer([review_reply()],hook=revoke)
        with self.assertRaises(AccessDenied):reviewer.review(self.execution,self.context,self.proposal)

    def test_changed_profile_or_context_cannot_reuse_approval(self):
        reviewer,model=self.reviewer([review_reply()]);reviewer.review(self.execution,self.context,self.proposal)
        other=ScriptedDirectorModel([]);other.configuration_hash="different"
        with self.assertRaises(ReviewConflict):SemanticReviewer(self.db.work,other).review(self.execution,self.context,self.proposal)
        with self.assertRaises(ReviewConflict):reviewer.review(self.execution,
            self.context.model_copy(update={"bundle_hash":"different"}),self.proposal)

    def test_lease_takeover_rebuilds_review_and_keeps_prior_precharge(self):
        def crash(*args):raise RuntimeError("simulated process loss")
        reviewer,_=self.reviewer([review_reply()],hook=crash)
        with self.assertRaises(RuntimeError):reviewer.review(self.execution,self.context,self.proposal)
        expires=self.execution.claim.lease_until
        self.db.clock=lambda:expires
        jobs=JobService(self.db.work)
        self.execution=JobExecution(jobs,jobs.claim("room-a",self.execution.claim.job_id,worker_id="review-takeover",ttl_seconds=900))
        context=review_context(self.db.work,self.execution,self.proposal)
        new_model=ScriptedDirectorModel([review_reply()],database=self.db)
        result=SemanticReviewer(self.db.work,new_model).review(self.execution,context,self.proposal)
        self.assertEqual(result.result.verdict,"approve")
        self.assertEqual(self.record().reserved_calls,2)

    def test_new_check_during_review_invalidates_the_input_even_without_world_version_change(self):
        from src_test.domain.game.checks import CheckRequest
        from src_test.service.check_service import CheckService
        def add_check(*args):
            CheckService(self.db.work).resolve("room-a",self.context.turn.turn_id,
                execution_id=self.context.turn.execution_id,expected_revision=self.context.turn.revision,
                request=CheckRequest(action_id="late-check",plan={"kind":"magic_spend","points":1}))
        reviewer,_=self.reviewer([review_reply()],hook=add_check)
        with self.assertRaises(ReviewConflict):reviewer.review(self.execution,self.context,self.proposal)
        self.assertFalse(self.record().results)
        with self.db.work() as work:self.assertEqual(work.sessions.get("room-a").state_version,2)

    def test_feedback_use_and_director_restart_are_atomic(self):
        reviewer,_=self.reviewer([review_reply("revise")])
        original=MemoryWork._state
        def failing(work,room,namespace,entity,payload,**kwargs):
            if payload.get("schema_version")=="semantic-review-1" and payload.get("applied_feedback_ids"):
                raise RuntimeError("simulated feedback write failure")
            return original(work,room,namespace,entity,payload,**kwargs)
        with patch.object(MemoryWork,"_state",failing),self.assertRaises(RuntimeError):
            ReviewedDirector(self.db.work,self.director,reviewer).run(self.execution)
        self.assertFalse(self.record().applied_feedback_ids)
        from src_test.domain.game.director import DirectorRun
        from history.harness.director_runner import work_id
        with self.db.work() as work:
            saved=DirectorRun.model_validate(work.states.get("room-a","director",work_id(self.context.turn.turn_id)).payload)
            self.assertEqual(saved.status,"draft_ready");self.assertEqual(saved.revisions,0)

    def test_feedback_cannot_be_forged_or_detached_from_saved_review(self):
        reviewer,_=self.reviewer([review_reply("revise")])
        evaluation=reviewer.review(self.execution,self.context,self.proposal)
        forged=evaluation.model_copy(update={"proposal_hash":"not-the-proposal"})
        with self.assertRaises(ReviewConflict):ReviewedDirector(self.db.work,self.director,reviewer)._request_revision(self.execution,forged)
        self.assertFalse(self.record().applied_feedback_ids)

    def test_input_budget_stops_before_provider_call_and_prompt_changes_refuse_cached_approval(self):
        reviewer,model=self.reviewer([],limits=ReviewLimits(max_input_chars=6000))
        with self.assertRaises(ReviewUnavailable):reviewer.review(self.execution,self.context,self.proposal)
        self.assertEqual(model.calls,0)
        self.assertEqual(self.record().status,"exhausted")
        other=SemanticReviewer(self.db.work,model)
        with self.assertRaises(ReviewConflict):other.review(self.execution,self.context,self.proposal)
