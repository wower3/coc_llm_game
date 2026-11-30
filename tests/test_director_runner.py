from copy import deepcopy
import json
import unittest

from src_test.domain.game.access import AccessDenied
from src_test.domain.game.director import (
    DirectorBusy, DirectorConflict, DirectorLimits, DirectorModelError, DirectorModelUnavailable, DirectorProtocolError,
)
from src_test.domain.game.jobs import JobConflict
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_runner import DirectorRunner,work_id
from src_test.service.job_service import JobExecution,JobService
from src_test.service.session_service import SessionService
from tests.director_fixtures import ScriptedDirectorModel,draft_data,seed_director
from tests.fakes_runtime import MemoryDatabase


def final(data=None):return {"content":json.dumps(data or draft_data(),ensure_ascii=False)}
def tool(name="scenario_excerpt",args=None,key="tool-1"):
    return {"content":"this unapproved scratch text must not become history",
        "tool_calls":[{"id":key,"name":name,"arguments":args or {"excerpt_id":"quote"}}]}


class DirectorRunnerTests(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase()
        self.owner,self.player,self.other,self.execution=seed_director(self.db)

    def runner(self,replies,**kwargs):
        model=ScriptedDirectorModel(replies,database=self.db,hook=kwargs.pop("hook",None))
        return DirectorRunner(self.db.work,model,**kwargs),model

    def authoritative(self):
        return {key:deepcopy(value) for key,value in self.db.data.items() if key!="jobs" and key!="states"}, {
            key:deepcopy(value) for key,value in self.db.data["states"].items() if key[1]!="director"}

    def test_native_read_loop_durable_draft_and_no_world_mutation(self):
        before=self.authoritative()
        runner,model=self.runner([tool(),final()])
        result=runner.run(self.execution)
        self.assertEqual((result.status,result.reserved_calls,result.tool_calls),("draft_ready",2,1))
        self.assertEqual(before,self.authoritative())
        self.assertTrue(result.draft.proposal.action.approach)
        self.assertEqual(model.requests[1][-1]["role"],"tool")
        self.assertNotIn("scratch text",json.dumps(model.requests[1]))
        frame=ContextManager(self.db.work).build(self.execution.claim)
        self.assertNotIn("director-work-1",frame.messages[1]["content"])
        with self.db.work() as work:
            self.assertEqual(work.states.get("room-a","director",work_id(result.turn_id)).payload["status"],"draft_ready")
            self.assertEqual(work.turns.get("room-a",result.turn_id).status,"processing")

    def test_repeated_run_reuses_candidate_without_another_model_request(self):
        runner,model=self.runner([final()])
        first=runner.run(self.execution)
        second=DirectorRunner(self.db.work,model).run(self.execution)
        self.assertEqual(first,second)
        self.assertEqual(model.calls,1)

    def test_unknown_write_tool_is_rejected_and_never_executes(self):
        runner,model=self.runner([tool("write_world",{"phase":"phase_c"}),final()])
        before=self.authoritative()
        result=runner.run(self.execution)
        self.assertEqual(result.status,"draft_ready")
        self.assertIn("rejected",model.requests[1][-1]["content"])
        self.assertEqual(before,self.authoritative())
        self.assertIn("tool_not_allowed",[t.code for t in result.trace])

    def test_duplicate_native_tool_ids_stop_without_reusing_results(self):
        reply=tool();reply["tool_calls"]*=2
        runner,model=self.runner([reply])
        result=runner.run(self.execution)
        self.assertEqual(result.error_code,"duplicate_tool_call_id")
        self.assertEqual(result.tool_calls,0)

    def test_wrong_phase_is_revised_without_changing_confirmed_state(self):
        runner,model=self.runner([final(draft_data("phase_c")),final()])
        result=runner.run(self.execution)
        self.assertEqual(result.status,"draft_ready")
        self.assertEqual(result.revisions,1)
        self.assertIn("confirmed_phase_id_mismatch",model.requests[1][-1]["content"])
        with self.db.work() as work:self.assertEqual(work.states.get("room-a","progress","current").payload["confirmed_phase_id"],"phase_a")

    def test_invented_event_or_unread_excerpt_citations_are_not_accepted(self):
        bad=draft_data(event_ids=("not-happened",),source_ids=("unread-quote",))
        runner,model=self.runner([final(bad)],limits=DirectorLimits(max_revisions=0))
        result=runner.run(self.execution)
        self.assertEqual(result.status,"exhausted")
        self.assertIsNone(result.draft)

    def test_malformed_json_and_root_list_have_bounded_repairs(self):
        runner,model=self.runner([{"content":"[]"},{"content":"not json"},final()])
        result=runner.run(self.execution)
        self.assertEqual(result.status,"draft_ready")
        self.assertEqual(result.revisions,2)
        self.assertNotIn("not json",json.dumps(model.requests[2]))

    def test_protocol_diagnostic_is_private_and_keeps_existing_repair_behavior(self):
        error = DirectorProtocolError("PRIVATE_ARGUMENTS", stage="tool_arguments_json", reason="json_syntax", tool_index=0)
        runner, model = self.runner([error, final()])
        result = runner.run(self.execution)
        self.assertEqual((result.status, result.revisions, result.reserved_calls, result.tool_calls), ("draft_ready", 1, 2, 0))
        self.assertIn(error.trace_code, [trace.code for trace in result.trace])
        self.assertIn("model_reply.invalid_protocol", model.requests[1][-1]["content"])
        self.assertNotIn("tool_arguments_json", model.requests[1][-1]["content"])
        self.assertNotIn("PRIVATE_ARGUMENTS", result.model_dump_json())

    def test_model_budget_is_reserved_and_is_not_reset_by_retry(self):
        runner,model=self.runner([tool()],limits=DirectorLimits(max_model_calls=1))
        result=runner.run(self.execution)
        self.assertEqual((result.status,result.reserved_calls),("exhausted",1))
        runner.run(self.execution,retry_failed=True)
        self.assertEqual(model.calls,1)

    def test_input_budget_exhausts_before_any_model_call(self):
        runner,model=self.runner([],limits=DirectorLimits(max_input_chars=6000))
        result=runner.run(self.execution)
        self.assertEqual(result.status,"exhausted")
        self.assertEqual(result.reserved_calls,0)
        self.assertEqual(model.calls,0)

    def test_tool_budget_stops_before_read_execution(self):
        runner,model=self.runner([tool()],limits=DirectorLimits(max_tool_calls=0))
        result=runner.run(self.execution)
        self.assertEqual(result.error_code,"tool_budget")
        self.assertEqual(result.tool_calls,0)

    def test_provider_failure_is_stored_and_requires_explicit_retry(self):
        runner,model=self.runner([DirectorModelUnavailable("private raw text"),final()])
        first=runner.run(self.execution)
        self.assertEqual((first.status,first.error_code),("failed","model_unavailable"))
        self.assertNotIn("private raw text",first.model_dump_json())
        runner.run(self.execution)
        self.assertEqual(model.calls,1)
        result=runner.run(self.execution,retry_failed=True)
        self.assertEqual((result.status,result.reserved_calls),("draft_ready",2))

    def test_network_failure_does_not_retry_sdk_request_implicitly(self):
        runner,model=self.runner([DirectorModelError("timeout")])
        result=runner.run(self.execution)
        self.assertEqual(result.error_code,"model_request_failed")
        self.assertEqual((result.reserved_calls,model.calls),(1,1))

    def test_another_handler_cannot_bill_same_live_attempt(self):
        conflicts=[]
        runner=None
        def competing(call,messages):
            try:runner.run(self.execution)
            except DirectorBusy:conflicts.append(True)
        runner,model=self.runner([final()],hook=competing)
        self.assertEqual(runner.run(self.execution).status,"draft_ready")
        self.assertEqual(conflicts,[True])
        self.assertEqual(model.calls,1)

    def test_lost_execution_cannot_store_late_reply(self):
        def expire(call,messages):self.db.clock=lambda:10**12
        runner,model=self.runner([final()],hook=expire)
        with self.assertRaises(JobConflict):runner.run(self.execution)
        with self.db.work() as work:
            record=work.states.get("room-a","director",work_id(self.execution.claim.turn_id)).payload
            self.assertEqual(record["status"],"calling")
            self.assertEqual(record["reserved_calls"],1)
            self.assertIsNone(record["draft"])

    def test_revoked_controller_cannot_store_model_output(self):
        def revoke(call,messages):SessionService(self.db.work).remove_member(self.owner,"room-a",self.player.user_id)
        runner,model=self.runner([final()],hook=revoke)
        with self.assertRaises(AccessDenied):runner.run(self.execution)

    def test_takeover_restarts_context_and_keeps_prior_reservation(self):
        def crash(call,messages):raise RuntimeError("simulated process loss")
        runner,model=self.runner([final()],hook=crash)
        with self.assertRaises(RuntimeError):runner.run(self.execution)
        expires=self.execution.claim.lease_until
        self.db.clock=lambda:expires
        jobs=JobService(self.db.work)
        fresh=jobs.claim("room-a",self.execution.claim.job_id,worker_id="takeover",ttl_seconds=900)
        new_model=ScriptedDirectorModel([final()],database=self.db)
        result=DirectorRunner(self.db.work,new_model).run(JobExecution(jobs,fresh))
        self.assertEqual((result.status,result.reserved_calls),("draft_ready",2))
        self.assertIn("previous_execution_lost",[t.code for t in result.trace])

    def test_changed_model_profile_cannot_silently_reuse_old_work(self):
        runner,model=self.runner([final()]);runner.run(self.execution)
        other=ScriptedDirectorModel([]);other.configuration_hash="different-profile"
        with self.assertRaises(DirectorConflict):DirectorRunner(self.db.work,other).run(self.execution)
