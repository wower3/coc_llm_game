from copy import deepcopy
import json
import unittest

from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable
from src_test.domain.game.jobs import JobConflict
from src_test.domain.game.narration import NarrationHistoryQuery
from src_test.domain.game.narration_work import NarrationBusy, NarrationConflict, NarrationLimits, NarrationWork
from src_test.domain.game.runtime_budget import RuntimeLimits
from src_test.domain.game.storage import RollbackOnlyError
from src_test.service.harness.narration_context import NarrationContextManager
from src_test.service.harness.narration_runner import NarrationRunner, change, group_change, replace_group, work_id
from src_test.service.harness.runtime_budget import RuntimeBudget, policy_id
from src_test.service.job_service import JobExecution, JobService
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel
from tests.narration_fixtures import insert_memory_history, memory_context


class ProtocolOutputReply(dict):
    """Explicit output-review double with protocol coverage, not semantic judgment."""
    def for_messages(self,messages):
        body=json.loads(self['content'])
        if body.get('verdict')=='approve':
            packet=json.loads(messages[1]['content'])
            body['coverage']={'unit_checks':[{'unit_id':u['unit_id'],'relation':'supported',
                'supporting_refs':body['supporting_refs'],'explanation':'Explicit protocol double.'}
                for u in packet['review_units']],
                'disclosure_checks':[{'ref':d['ref'],'status':'preserved','explanation':'Explicit protocol double.'}
                for d in packet['authorized_input']['current_approved_disclosures']]}
        return {'content':json.dumps(body)}


def verdict(ref, value="approve", *, category="unsupported_addition", quote=""):
    result={"verdict":value,"summary":"test-only output review; not actual semantic judgment",
        "supporting_refs":[ref],"issues":[] if value=="approve" else [{"category":category,
            "explanation":"test-only issue","revision_hint":"Use only the approved current disclosure.",
            "quote":quote,"supporting_refs":[ref]}]}
    return ProtocolOutputReply({"content":json.dumps(result)})


class NarrationRunnerTests(unittest.TestCase):
    def setUp(self):
        self.db,self.owner,self.player,self.other,self.execution,self.receipt=memory_context()
        self.contexts=NarrationContextManager(self.db.work)
        self.frame=self.contexts.build(self.execution.claim,character_ids=("actor-a",))
        self.ref=self.frame.data["current_approved_disclosures"][0]["ref"]
        self.approved=self.frame.data["current_approved_disclosures"][0]["text"]

    def runner(self, drafts, reviews, **options):
        options.setdefault('render_mode','model_rewrite')
        model=ScriptedDirectorModel(drafts,database=self.db,hook=options.pop("model_hook",None))
        reviewer=ScriptedDirectorModel(reviews,database=self.db,hook=options.pop("review_hook",None))
        return NarrationRunner(self.db.work,model,reviewer,**options),model,reviewer

    def saved(self):
        return NarrationWork.model_validate(self.db.data["states"][("room-a","director",work_id(self.execution.claim.turn_id))].payload)

    def messages(self):return list(self.db.data["outbox"].values())

    def test_approved_output_is_atomic_idempotent_and_never_repeats_settlement(self):
        before_events=deepcopy(self.db.data["events"])
        runner,model,reviewer=self.runner([{"content":self.approved}],[verdict(self.ref)])
        first=runner.run(self.execution);again=runner.run(self.execution)
        self.assertEqual(first,again);self.assertEqual(first.status,"completed")
        self.assertEqual((model.calls,reviewer.calls),(1,1))
        self.assertEqual(len(self.messages()),1)
        self.assertEqual(self.messages()[0].payload["text"],self.approved)
        self.assertEqual(self.messages()[0].audience,(self.player.user_id,))
        self.assertNotIn("mode",self.messages()[0].payload)
        self.assertNotIn("review",self.messages()[0].payload)
        self.assertEqual(self.db.data["events"],before_events)
        self.assertEqual(self.db.data["sessions"]["room-a"].state_version,self.receipt.state_version)
        self.assertEqual(self.saved().reserved_calls,2)
        self.assertEqual(len([j for j in self.db.data["jobs"].values() if j.kind=="publication"]),1)

    def test_revise_regenerates_entire_draft_and_uses_fresh_independent_review(self):
        runner,model,reviewer=self.runner([{"content":"Unsupported promise."},{"content":self.approved}],
            [verdict(self.ref,"revise"),verdict(self.ref)])
        result=runner.run(self.execution)
        self.assertEqual((result.status,model.calls,reviewer.calls),("completed",2,2))
        self.assertIn("output_review_feedback_not_history",model.requests[1][-1]["content"])
        self.assertNotIn("test-only issue",json.dumps(reviewer.requests[1]))
        self.assertEqual(self.saved().revisions,1)
        self.assertEqual(self.messages()[0].payload["text"],self.approved)

    def test_unchanged_revised_draft_reuses_negative_cache_then_copies_only_approved_text(self):
        runner,model,reviewer=self.runner([{"content":"same unsupported claim"}]*2,[verdict(self.ref,"revise")])
        result=runner.run(self.execution)
        self.assertEqual((model.calls,reviewer.calls),(2,1))
        self.assertEqual(result.fallback_groups,1)
        self.assertEqual(self.messages()[0].payload["text"],self.approved)

    def test_reject_or_uncertain_never_approves_free_draft(self):
        for value in ("reject","uncertain"):
            with self.subTest(value=value):
                self.setUp()
                runner,_,_=self.runner([{"content":"UNAPPROVED"}],[verdict(self.ref,value)])
                result=runner.run(self.execution)
                self.assertEqual(result.fallback_groups,1)
                self.assertEqual(self.messages()[0].payload["text"],self.approved)
                self.assertEqual(self.saved().groups[0].evaluations[0].result.verdict,value)

    def test_source_problem_holds_without_even_copying_the_approved_source(self):
        runner,model,reviewer=self.runner([{"content":"uncertain"}],[verdict(self.ref,"uncertain",category="source_problem")])
        result=runner.run(self.execution)
        self.assertEqual(result.status,"needs_evidence")
        self.assertEqual(self.messages(),[])
        self.assertEqual(runner.run(self.execution),result)
        self.assertEqual((model.calls,reviewer.calls),(1,1))
        self.assertEqual(self.db.data["jobs"][("room-a",self.execution.claim.job_id)].status,"failed")

    def test_local_model_cap_preserves_precharge_and_falls_back_without_another_request(self):
        runner,model,reviewer=self.runner([{"content":"unreviewed"}],[],limits=NarrationLimits(max_model_calls=1))
        result=runner.run(self.execution)
        self.assertEqual((model.calls,reviewer.calls,self.saved().reserved_calls),(1,0,1))
        self.assertEqual(result.fallback_groups,1)

    def test_runtime_budget_includes_other_stages_and_blocks_before_new_api_call(self):
        budget=RuntimeBudget(RuntimeLimits(max_model_calls=1))
        from src_test.domain.scenario.preparation import digest
        key="director-"+digest(self.execution.claim.turn_id)
        with self.db.work() as work:
            work.states.put("room-a","director",key,{"session_id":"room-a","turn_id":self.execution.claim.turn_id,
                "reserved_calls":1,"tool_calls":0,"total_input_chars":100})
            work.commit()
        runner,model,reviewer=self.runner([],[],runtime_budget=budget)
        result=runner.run(self.execution)
        self.assertEqual((model.calls,reviewer.calls,self.saved().reserved_calls),(0,0,0))
        self.assertEqual(result.fallback_groups,1)

    def test_provider_failure_uses_source_copy_and_does_not_persist_raw_error(self):
        for error in (DirectorModelError("PRIVATE_EXCEPTION",code="PRIVATE_SECRET"),DirectorModelUnavailable("PRIVATE_EXCEPTION")):
            self.setUp()
            runner,_,_=self.runner([error],[])
            result=runner.run(self.execution)
            self.assertEqual(result.fallback_groups,1)
            self.assertNotIn("PRIVATE_",self.saved().model_dump_json())
            self.assertEqual(self.saved().reserved_calls,1)

    def test_review_format_budget_does_not_default_approve(self):
        runner,_,reviewer=self.runner([{"content":"UNAPPROVED"}],[{"content":"bad json"}]*2,
            limits=NarrationLimits(max_format_revisions=1))
        result=runner.run(self.execution)
        self.assertEqual(result.fallback_groups,1)
        self.assertEqual(reviewer.calls,2)
        self.assertEqual(self.messages()[0].payload["text"],self.approved)

    def test_review_cannot_reference_unprovided_fact_or_quote(self):
        bad=verdict("invented")
        runner,_,reviewer=self.runner([{"content":self.approved}],[bad,verdict(self.ref)])
        result=runner.run(self.execution)
        self.assertEqual(result.fallback_groups,0)
        self.assertEqual(reviewer.calls,2)

    def test_tools_are_scoped_and_review_receives_actual_extra_history_not_director_data(self):
        insert_memory_history(self.db,self.receipt,[("approved prior text",["actor-a"])])
        tool={"tool_calls":[{"id":"h1","name":"narration_history","arguments":{}}]}
        runner,model,reviewer=self.runner([tool,{"content":self.approved}],[verdict(self.ref)])
        runner.run(self.execution)
        data=json.loads(reviewer.requests[0][1]["content"])
        self.assertEqual(data["additional_authorized_history"][0]["text"],"approved prior text")
        self.assertNotIn("private-history-event",json.dumps(reviewer.requests))
        self.assertNotIn("test-private-event",json.dumps(model.requests))
        self.assertEqual(self.saved().tool_calls,1)

    def test_duplicate_tool_ids_or_tool_budget_stop_with_exact_source_copy(self):
        call={"id":"same","name":"narration_history","arguments":{}}
        for replies,limits in (([{"tool_calls":[call,call]}],NarrationLimits()),
            ([{"tool_calls":[call]}],NarrationLimits(max_tool_calls=0))):
            self.setUp();runner,_,_=self.runner(replies,[],limits=limits)
            self.assertEqual(runner.run(self.execution).fallback_groups,1)
            self.assertEqual(self.messages()[0].payload["text"],self.approved)

    def test_unavailable_director_tool_is_safely_rejected_not_executed(self):
        runner,model,_=self.runner([{"tool_calls":[{"id":"x","name":"calculate_check","arguments":{}}]},
            {"content":self.approved}],[verdict(self.ref)])
        runner.run(self.execution)
        self.assertIn("unavailable_narration_read",model.requests[1][-1]["content"])
        self.assertEqual(len(self.db.data["checks"]),0)

    def test_empty_approved_disclosure_completes_without_api_placeholder_or_publication(self):
        self.db,_,_,_,self.execution,_=memory_context(disclosures=[])
        runner,model,reviewer=self.runner([],[])
        result=runner.run(self.execution)
        self.assertEqual((result.status,result.message_ids),("completed",()))
        self.assertEqual((model.calls,reviewer.calls),(0,0))
        self.assertFalse(any(j.kind=="publication" for j in self.db.data["jobs"].values()))
        self.assertEqual(runner.run(self.execution),result)

    def test_large_source_cannot_be_truncated_into_fallback(self):
        self.db,_,_,_,self.execution,_=memory_context(disclosures=[{"text":"authorized"*100,
            "character_ids":["actor-a"],"source_event_ids":["current-private-event-id"]}])
        runner,_,_=self.runner([DirectorModelUnavailable()],[],limits=NarrationLimits(max_output_chars=100))
        result=runner.run(self.execution)
        self.assertEqual(result.status,"needs_evidence")
        self.assertEqual(self.messages(),[])

    def test_source_or_profile_change_after_preparation_is_not_implicitly_accepted(self):
        runner,_,_=self.runner([],[])
        runner._start(self.execution)
        other,_,_=self.runner([],[],limits=NarrationLimits(max_model_calls=11))
        with self.assertRaises(NarrationConflict):other.run(self.execution)

    def test_old_tool_feedback_profile_is_refused_without_fallback_or_writes(self):
        previous, _, _ = self.runner([], [], contract_guidance=False)
        previous._start(self.execution)
        before = deepcopy(self.db.data)
        current, model, reviewer = self.runner([], [], contract_guidance=True)
        with self.assertRaises(NarrationConflict):
            current.run(self.execution)
        self.assertEqual((model.calls, reviewer.calls), (0, 0))
        self.assertEqual(self.db.data, before)

    def test_two_handlers_cannot_own_same_live_attempt(self):
        runner,_,_=self.runner([],[])
        runner._start(self.execution)
        with self.assertRaises(NarrationBusy):runner.run(self.execution)

    def test_model_loss_and_takeover_preserve_used_calls_and_staged_candidate(self):
        def crash(*args):raise RuntimeError("simulated crash")
        runner,_,_=self.runner([{"content":self.approved}],[],model_hook=crash)
        with self.assertRaises(RuntimeError):runner.run(self.execution)
        self.assertEqual(self.saved().reserved_calls,1)
        expires=self.execution.claim.lease_until;self.db.clock=lambda:expires
        claim=JobService(self.db.work).claim("room-a",self.execution.claim.job_id,worker_id="new",ttl_seconds=900)
        self.execution=JobExecution(JobService(self.db.work),claim)
        resumed,model,reviewer=self.runner([{"content":self.approved}],[verdict(self.ref)])
        self.assertEqual(resumed.run(self.execution).status,"completed")
        self.assertEqual(self.saved().reserved_calls,3)

    def test_approved_candidate_survives_crash_without_rebilling_on_takeover(self):
        runner,model,reviewer=self.runner([{"content":self.approved}],[verdict(self.ref)])
        original=runner._finish
        runner._finish=lambda *args:(_ for _ in ()).throw(RuntimeError("crash before finish"))
        with self.assertRaises(RuntimeError):runner.run(self.execution)
        self.assertEqual(self.saved().groups[0].status,"approved")
        expires=self.execution.claim.lease_until;self.db.clock=lambda:expires
        claim=JobService(self.db.work).claim("room-a",self.execution.claim.job_id,worker_id="takeover",ttl_seconds=900)
        self.execution=JobExecution(JobService(self.db.work),claim)
        recreated,again,againreview=self.runner([],[])
        self.assertEqual(recreated.run(self.execution).status,"completed")
        self.assertEqual((again.calls,againreview.calls),(0,0))

    def test_expired_execution_cannot_accept_reply_or_write_output(self):
        def expire(*args):self.db.clock=lambda:10**12
        runner,_,_=self.runner([{"content":self.approved}],[],model_hook=expire)
        with self.assertRaises(JobConflict):runner.run(self.execution)
        self.assertEqual(self.messages(),[])
        self.assertEqual(self.saved().reserved_calls,1)

    def test_revoked_recipient_stops_output_without_changing_world(self):
        def revoke(*args):SessionService(self.db.work).remove_member(self.owner,"room-a",self.player.user_id)
        runner,_,_=self.runner([{"content":self.approved}],[verdict(self.ref)],review_hook=revoke)
        result=runner.run(self.execution)
        self.assertEqual(result.status,"stopped")
        self.assertEqual(result.error_code,"recipient_unavailable")
        self.assertEqual(self.messages(),[])

    def test_output_receipt_and_messages_roll_back_together(self):
        runner,_,_=self.runner([{"content":self.approved}],[verdict(self.ref)])
        original=runner._finish
        # Fail the outbox append inside the real finishing transaction.
        real_factory=self.db.work
        from contextlib import contextmanager
        @contextmanager
        def failing():
            with real_factory() as work:
                def fail(*args):raise RuntimeError("simulated outbox persistence failure")
                work.outbox.append=fail
                yield work
        def crashfinish(execution,record,frames):
            runner.work_factory=failing
            return original(execution,record,frames)
        runner._finish=crashfinish
        with self.assertRaises(RuntimeError):runner.run(self.execution)
        self.assertEqual(self.messages(),[])
        self.assertEqual(self.saved().status,"running")
        self.assertEqual(self.db.data["jobs"][("room-a",self.execution.claim.job_id)].status,"running")

    def test_forged_free_approval_or_changed_verbatim_copy_cannot_finish(self):
        runner,_,_=self.runner([],[])
        record,frames=runner._start(self.execution)
        forged=replace_group(record,0,group_change(record.groups[0],status="approved",draft="invented",output_text="invented"))
        record=runner._update(self.execution,record.attempt_id,lambda r:forged)
        with self.assertRaises(NarrationConflict):runner._finish(self.execution,record,frames)
        self.assertEqual(self.messages(),[])

    def test_completed_outbox_tampering_is_detected_on_retry(self):
        runner,_,_=self.runner([{"content":self.approved}],[verdict(self.ref)])
        result=runner.run(self.execution)
        key=("room-a",result.message_ids[0]);row=self.db.data["outbox"][key]
        self.db.data["outbox"][key]=row.model_copy(update={"payload":{"text":"changed"}})
        with self.assertRaises(NarrationConflict):runner.run(self.execution)

    def test_distinct_audiences_have_distinct_context_review_and_actual_recipients(self):
        self.db,_,self.player,self.other,self.execution,_=memory_context(disclosures=[
            {"text":text,"character_ids":[char],"source_event_ids":["current-private-event-id"]}
            for text,char in (("A_ONLY","actor-a"),("B_ONLY","actor-b"))])
        contexts=NarrationContextManager(self.db.work)
        refs=[contexts.build(self.execution.claim,character_ids=(c,)).data["current_approved_disclosures"][0]["ref"] for c in ("actor-a","actor-b")]
        runner,model,reviewer=self.runner([{"content":"A_ONLY"},{"content":"B_ONLY"}],[verdict(r) for r in refs])
        result=runner.run(self.execution)
        self.assertEqual(len(result.message_ids),2)
        self.assertEqual([m.audience for m in self.messages()],[(self.player.user_id,),(self.other.user_id,)])
        self.assertNotIn("B_ONLY",json.dumps(model.requests[0]))
        self.assertNotIn("A_ONLY",json.dumps(reviewer.requests[1]))
