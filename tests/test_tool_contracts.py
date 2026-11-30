"""The advertised tool contracts reach their adapters, and rejections target public fields."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from src_test.domain.game.context import ContextRecordUnavailable, ModelRuntimeRecordQuery
from src_test.service.harness import short_tools as old
from src_test.service.harness import tool_contracts as current
from src_test.service.harness.short_actions import check_request, prepare
from tests import test_atomic_director_tools as fixtures
from tests import test_scene_consistency as scene_fixtures
from tests.test_director_actions import call
from src_test.service.harness.event_references import history_reference_aliases, project_event_references, resolve_event_references
from src_test.service.harness.material_view import brief_turn_history


class ReadSpy:
    def __init__(self): self.calls=[]
    def find_scenario(self, claim, binding, request, text, document):
        self.calls.append(request);return request
    def query(self, claim, binding, query):
        self.calls.append(query);return query
    def invoke(self, claim, binding, name, arguments):
        self.calls.append(arguments);return SimpleNamespace(data=arguments)
    def read_scenario_ref(self, claim, binding, ref, **kwargs):
        self.calls.append((ref,kwargs));return ref


class ToolContractBoundaryTests(unittest.TestCase):
    def test_history_refs_are_inline_and_each_alias_resolves_one_occurrence(self):
        refs = ["occurrence-" + char * 64 for char in "abc"]
        turns = [{"facts":"先前发生的事实", "moves":[], "refs":[refs[0]]},
                 {"facts":"两项已确认事实", "moves":[], "refs":refs[1:]}]
        frame = SimpleNamespace(data={"scenario_guide_not_history":{"entity_index":[]},
            "runtime_confirmed":{"active_character":{"character_id":"actor"}, "approved_turns":turns}})
        aliases = history_reference_aliases(turns)
        self.assertEqual(aliases, {"H1":refs[0], "H2.1":refs[1], "H2.2":refs[2]})
        packet = {"references":{"directory":["报社 · 实体引用 location_newspaper"]}}
        lines = project_event_references(brief_turn_history(frame, packet, inline_references=True), aliases)
        self.assertEqual(lines, ["回合 1 [H1]｜先前发生的事实", "回合 2 [H2.1、H2.2]｜两项已确认事实"])
        self.assertEqual(packet["references"]["directory"], ["报社 · 实体引用 location_newspaper"])
        self.assertEqual(resolve_event_references({"evidence":["H2.2"], "ref":"occurrence/H1"}, aliases),
                         {"evidence":[refs[2]], "ref":"occurrence/"+refs[0]})
        brief_turn_history(frame, packet)
        self.assertIn("可查发生记录", packet["references"]["directory"][1])

    def test_history_read_contract_declares_aliases_and_unknown_alias_is_unavailable(self):
        kind = current.declarations(old.SEPARATE_PROMPT_BASE, history_references=True)["read_record"][0]
        for ref in ("H1", "H4.2"):
            with self.subTest(ref=ref):
                request = kind(ref=ref)
                with self.assertRaises(ContextRecordUnavailable):current.read(self.scope(),None,"read_record",request)
                with self.assertRaises(ValidationError):current.ReadRecord(ref=ref)

    def scope(self):
        return SimpleNamespace(contexts=ReadSpy(), frame=SimpleNamespace(binding=None))

    def test_all_runtime_collections_and_supported_short_ids_dispatch(self):
        for ref in ("world/current", "npc/npc_example", "inventory/item", "gameplay/current", "opportunity/policy",
                    "occurrence/event", "check/calculation", "knowledge/known", "confirmation/request",
                    "occurrence-abc", "check-abc", "knowledge-abc", "confirmation-abc", "npc/a/b", "npc/人物 编号"):
            with self.subTest(ref=ref):
                scope=self.scope();current.read(scope,None,"read_record",current.ReadRecord(ref=ref))
                self.assertEqual(len(scope.contexts.calls),1)

    def test_unsupported_or_oversize_refs_fail_at_public_boundary(self):
        for ref in ("npc_example", "entities/npc_example", "character/other", "npc/"+"x"*129, "npc/"):
            with self.subTest(ref=ref), self.assertRaises(ValidationError):current.ReadRecord(ref=ref)

    def test_source_search_and_index_boundaries_match_internal_queries(self):
        for args in ({"document":"source","text":"x"*200,"after":0,"limit":10},
                     {"collection":"entities","after":"x"*96,"limit":20}):
            scope=self.scope();current.read(scope,None,"find_scenario",current.FindScenario(**args))
            self.assertEqual(len(scope.contexts.calls),1)
        for args in ({"document":"source","text":"term","after":"cursor"},
                     {"document":"source","text":"term","limit":11},
                     {"after":1},{"text":"x"*201},{"after":"x"*97}):
            with self.subTest(args=args), self.assertRaises(ValidationError):current.FindScenario(**args)

    def test_pdf_search_contract_has_no_document_search_or_integer_cursor(self):
        for args in ({"document":"source"},{"after":2}):
            with self.assertRaises(ValidationError):current.FindRoomScenario(**args)
        self.assertIsNone(current.FindRoomScenario(text="a",limit=20).document)

    def test_read_scenario_reference_and_cursor_types_match_definition_query(self):
        for ref in ("npc_example","quote","background","keeper:3"):
            scope=self.scope();current.read(scope,None,"read_scenario",current.ReadScenario(ref=ref))
            self.assertTrue(scope.contexts.calls[-1][1]["contract_guidance"])
        for args in ({"ref":"npc/example"},{"ref":"keeper:-1"},{"ref":"x"*97},{"ref":"quote","start":True}):
            with self.assertRaises(ValidationError):current.ReadScenario(**args)

    def test_regular_check_variants_convert_to_real_plan_without_hidden_validation(self):
        record=SimpleNamespace(action_bindings={})
        for choice in ({"skill":"spot_hidden"},{"attribute":"appearance"},{"luck":True},
                       {"dice":"1"*128},{"san":["0","1d6"]}):
            request=current.AgentCheck(goal="协议检定",reason="核对格式",**choice)
            _, args=check_request(record,"check",request,guided=True)
            from src_test.service.harness.short_actions import CHECK_PLAN
            CHECK_PLAN.validate_python(args["plan"])
        for choice in ({},{"skill":"spot_hidden","luck":True},{"dice":"x"*129},
                       {"san":["0","x"*129]},{"luck":"true"},{"skill":"spot_hidden","push":True,"risk":"失败","required":True}):
            with self.subTest(choice=choice),self.assertRaises(ValidationError):
                current.AgentCheck(goal="协议检定",reason="核对格式",**choice)

    def test_combat_targets_and_condition_subjects_match_internal_models(self):
        for kind in ("combat_exchange","cause_sanity"):
            with self.assertRaises(ValidationError):current.CombatParameters(kind=kind,goal="核对")
            current.CombatParameters(kind=kind,goal="核对",target="configured")
        current.CombatParameters(kind="advance_combat_round",goal="下一轮")
        value=current.ConditionChangeV2(subject={"kind":"npc","id":"npc_example"},condition="shaken",present=True,evidence=["e1"])
        old.PrepareState.model_validate(value.state_arguments())
        with self.assertRaises(ValidationError):
            current.ConditionChangeV2(subject={"kind":"location","id":"location"},condition="shaken",present=True,evidence=["e1"])
        with self.assertRaises(ValidationError):
            current.ConditionChangeV2(subject={"kind":"npc","id":"npc"},condition="shaken",present=False,until=1,evidence=["e1"])

    def test_attribute_names_are_explicit_without_exposing_full_card(self):
        current.ReadInvestigatorValue(kind="attribute",key="appearance")
        with self.assertRaises(ValidationError) as caught:current.ReadInvestigatorValue(kind="attribute",key="app")
        spec=old.specs({"read_investigator_value":current.READ_TOOLS["read_investigator_value"]})[0]
        result=current.argument_feedback(caught.exception,spec,tool="read_investigator_value")
        self.assertIn("appearance",result["instruction"])
        self.assertNotIn("'app'",json.dumps(result))

    def test_every_atomic_preparation_converts_to_the_shared_intent(self):
        from src_test.service.harness.atomic_tools import ATOMIC_GROUPS, BASIC_ATOMIC
        samples={
            "prepare_item_transfer":{"item":"item","destination":{"kind":"npc","id":"npc"},"evidence":["e1"]},
            "prepare_payment":{"from_account":"a","to_account":"b","cents":1,"evidence":["e1"]},
            "prepare_disclosure":{"text":"已批准的事实","audience":["actor"],"sources":["e1"]},
            "prepare_knowledge_grant":{"text":"已批准的事实","audience":["actor"],"source_event":"e1"},
            "prepare_time_advance":{"minutes":1,"evidence":["e1"]},
            "prepare_condition_change":{"subject":{"kind":"npc","id":"npc"},"condition":"shaken","present":True,"evidence":["e1"]},
            "prepare_npc_move":{"npc":"npc","location":None,"evidence":["e1"]},
            "prepare_world_location":{"location":"loc","evidence":["e1"]},
            "prepare_state_value":{"key":"known","value":True,"evidence":["e1"]},
        }
        for group in ATOMIC_GROUPS.values():
            for name,(model,_) in current.action_declarations(group).items():
                if name not in samples:continue
                with self.subTest(action=name):
                    old.PrepareState.model_validate(model.model_validate(samples[name]).state_arguments())
        basic={**samples,"prepare_condition_change":{"npc":"npc","condition":"shaken","present":False,"evidence":["e1"]}}
        preview=SimpleNamespace(npc=lambda ref:SimpleNamespace(value=SimpleNamespace(conditions=("shaken",))))
        for name,(model,_) in BASIC_ATOMIC.items():
            value=model.model_validate(basic[name])
            converted=value.state_arguments(preview) if name=="prepare_condition_change" else value.state_arguments()
            old.PrepareState.model_validate(converted)

    def test_script_and_memory_state_errors_do_not_claim_schema_mismatch(self):
        from src_test.domain.game.summary import SummaryConflict
        feedback=current.read_feedback(SummaryConflict("unknown_memory_source_cursor"),tool="run_script")
        self.assertEqual(feedback["code"],"memory_cursor_not_available")
        self.assertIn("after_ref",feedback["instruction"])
        self.assertNotIn("schema",feedback["instruction"])
        feedback=current.budget_feedback("read_record",room=False)
        self.assertIn("field",feedback["instruction"])
        self.assertIn("不接受limit",feedback["instruction"])

    def test_older_formal_resource_operations_declare_conditional_requirements(self):
        for args in ({"kind":"magic_spend","goal":"核对"},{"kind":"claim_reward","goal":"核对"}):
            with self.assertRaises(ValidationError):current.ResourceParameters(**args)
        current.ResourceParameters(kind="magic_spend",goal="核对",points=0)
        current.ResourceParameters(kind="claim_reward",goal="核对",target="configured")
        for args in ({"kind":"move","evidence":["e1"]},
                     {"kind":"transfer_item","target":"item","evidence":["e1"]},
                     {"kind":"advance_time","amount":0,"evidence":["e1"]},
                     {"kind":"advance_time","amount":2147483648,"evidence":["e1"]},
                     {"kind":"transfer_cash","target":"Invalid Account","to_account":"b","amount":1,"evidence":["e1"]},
                     {"kind":"set_condition","subject":{"kind":"npc","id":"npc"},"condition":"shaken","present":False,"until":1,"evidence":["e1"]},
                     {"kind":"disclosure","evidence":["e1"]},
                     {"kind":"set_condition","subject":{"kind":"location","id":"loc"},"condition":"shaken","evidence":["e1"]}):
            with self.subTest(args=args),self.assertRaises(ValidationError):current.PrepareState(**args)
        self.assertEqual(current.PrepareState(kind="disclosure",text="事实",evidence=["e1"]).audience,())


class ToolContractJourneyTests(unittest.TestCase):
    start=fixtures.AtomicDirectorToolsTests.start
    harness=fixtures.AtomicDirectorToolsTests.harness
    prepare=scene_fixtures.SceneConsistencyTests.prepare

    def stay(self, operations=()):
        value=scene_fixtures.candidate("宅邸","调查员仍在宅邸观察周围。","你仍在宅邸。")
        value["operations"]=list(operations)
        return value

    def seed_history(self):
        from src_test.service.job_service import JobExecution
        from src_test.service.settlement_service import SettlementService
        from tests.context_fixtures import begin_director, finish_output
        from tests.settlement_fixtures import TestReviewer, occurrence, proposal
        self.prepare()
        with self.db.work() as work:turn=work.turns.get("room-a", self.execution.claim.turn_id)
        ref="occurrence-"+"a"*64
        plan=proposal(occurrence(ref),version=turn.command.expected_state_version).model_copy(
            update={"fact_summary":"调查员已经与报社编辑交谈。"})
        SettlementService(self.db.work,reviewer=TestReviewer()).settle(self.player,"room-a",turn.turn_id,
            execution_id=turn.execution_id,expected_revision=turn.revision,proposal=plan)
        finish_output(self.db.work,"room-a",turn.turn_id,self.player)
        self.execution=JobExecution(self.jobs,begin_director(self.db.work,self.player,"room-a",ttl=900))
        return ref

    def test_inline_history_is_direct_evidence_without_query_and_reaches_review(self):
        ref=self.seed_history()
        args={**self.stay(),"evidence":["H1"]}
        h=self.harness([call("propose_turn",args)],version=30)
        staged=h.reviewed_director.director.run(self.execution)
        self.assertEqual(staged.status,"draft_ready")
        self.assertEqual(staged.staged_proposal.shared_evidence[0].id,ref)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        text=self.model.requests[0][1]["content"]
        self.assertIn("回合 1 [H1]",text)
        self.assertNotIn("可查发生记录",text)
        self.assertNotIn(ref,text)
        self.assertEqual((self.model.calls,self.reviewer.calls),(1,1))
        self.assertEqual(h.reviewed_director.reviewer.semantic_version,16)

    def test_known_and_unknown_history_reads_use_the_correct_feedback(self):
        self.seed_history()
        h=self.harness([call("read_record",{"ref":"H1"},"known"),
            call("read_record",{"ref":"H99"},"unknown"),call("propose_turn",self.stay(),"submit")],version=30)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        self.assertEqual(json.loads(self.model.requests[1][-1]["content"])["status"],"ok")
        self.assertEqual(json.loads(self.model.requests[2][-1]["content"])["code"],"runtime_record_not_available")

    def test_v29_director_and_v15_review_are_cached_under_v30(self):
        from tests.review_fixtures import review_context
        self.prepare()
        h=self.harness([call("propose_turn",self.stay())],version=29)
        old=h.reviewed_director.director.run(self.execution)
        context=review_context(self.db.work,self.execution,old.staged_proposal)
        approved=h.reviewed_director.reviewer.review(self.execution,context,old.staged_proposal)
        new=self.harness([],version=30)
        restored=new.reviewed_director.director.run(self.execution)
        self.assertEqual((restored.profile,restored.staged_proposal),(old.profile,old.staged_proposal))
        self.assertEqual(new.reviewed_director.reviewer.review(self.execution,context,old.staged_proposal),approved)
        self.assertEqual((self.model.calls,self.reviewer.calls),(0,0))

    def test_bad_reference_then_qualified_npc_read_reaches_settlement(self):
        self.prepare()
        h=self.harness([call("read_record",{"ref":"npc-1"},"bad"),
            call("read_record",{"ref":"npc/npc-1"},"good"),call("propose_turn",self.stay(),"submit")],version=29)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        response=json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(response["validation_stage"],"public_arguments")
        self.assertIn("npc/npc_example",response["instruction"])
        self.assertEqual(json.loads(self.model.requests[2][-1]["content"])["status"],"ok")

    def test_directory_tells_which_read_tool_to_use(self):
        self.prepare()
        h=self.harness([call("find_scenario",{"collection":"entities","text":"宅邸"},"find"),
            call("read_scenario",{"ref":"loc_x"},"read"),call("propose_turn",self.stay(),"submit")],version=29)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        response=json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(response["result"]["items"][0]["read_with"],"read_scenario")

    def test_nested_scene_error_names_the_fix_and_preserves_required_field(self):
        self.prepare();wrong={**self.stay(),"scene_after":"宅邸"}
        h=self.harness([call("propose_turn",wrong,"wrong"),call("propose_turn",self.stay(),"fixed")],version=29)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        feedback=json.loads(self.model.requests[1][-1]["content"])
        self.assertIn("移除最外层scene_after",feedback["instruction"])
        self.assertIn("settlement.scene_after",feedback["instruction"])

    def test_loaded_action_feedback_uses_arguments_path_and_actual_schema(self):
        self.prepare()
        h=self.harness([call("skill",{"name":"scene-state"},"load"),
            call("run_action",{"action":"prepare_npc_move","arguments":{"npc":"npc-1","evidence":["e1"]}},"bad"),
            call("propose_turn",self.stay(),"submit")],version=29)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        loaded=json.loads(self.model.requests[1][-1]["content"])["result"]["content"]
        self.assertIn('"required": ["evidence", "npc", "location"]',loaded)
        self.assertNotIn("propose_turn.events",loaded)
        feedback=json.loads(self.model.requests[2][-1]["content"])
        self.assertIn({"path":["arguments","location"],"type":"missing"},feedback["issues"])

    def test_script_feedback_uses_arguments_path(self):
        self.prepare()
        h=self.harness([call("skill",{"name":"memory"},"load"),
            call("run_script",{"script":"filter_memory_sources","arguments":{"limit":21}},"bad"),
            call("propose_turn",self.stay(),"submit")],version=29)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        feedback=json.loads(self.model.requests[2][-1]["content"])
        self.assertIn({"path":["arguments","limit"],"type":"less_than_equal"},feedback["issues"])

    def test_internal_conversion_failure_is_not_blame_on_public_schema(self):
        self.prepare()
        try:ModelRuntimeRecordQuery(collection="PRIVATE_VALUE",record_id="private")
        except ValidationError as error:invalid=error
        h=self.harness([call("read_record",{"ref":"npc/npc-1"},"read"),
                        call("propose_turn",self.stay(),"submit")],version=29)
        with patch.object(old.TurnTools,"_read",side_effect=invalid):
            self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        feedback=json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(feedback["code"],"tool_contract_mismatch")
        self.assertFalse(feedback["retryable"])
        self.assertNotIn("PRIVATE_VALUE",json.dumps(feedback))

    def test_v28_work_keeps_original_schema_on_v29_recovery(self):
        self.prepare()
        old_runner=self.harness([call("propose_turn",self.stay())],version=28).reviewed_director.director
        result=old_runner.run(self.execution)
        new_runner=self.harness([],version=29).reviewed_director.director
        recovered=new_runner.run(self.execution)
        self.assertEqual(recovered.profile,result.profile)
        self.assertEqual(recovered.staged_proposal,result.staged_proposal)
        self.assertEqual(self.model.calls,0)

    def test_formal_default_also_gets_read_contracts_without_changing_its_turn_shape(self):
        self.prepare()
        h=self.harness([call("read_record",{"ref":"npc-1"},"bad"),
            call("read_record",{"ref":"npc/npc-1"},"read"),fixtures.Submit("你留在宅邸。")],version=9)
        self.assertEqual(h.reviewed_director.run(self.execution).status,"completed")
        self.assertTrue(h.reviewed_director.director.tool_contracts_v2)
        self.assertNotIn("FinishedSceneSettlement",self.model.tools[0]["propose_turn"]["parameters"].get("$defs",{}))
        feedback=json.loads(self.model.requests[1][-1]["content"])
        self.assertEqual(feedback["validation_stage"],"public_arguments")

    def test_formal_old_profile_can_resume_under_new_contract_defaults(self):
        self.prepare()
        legacy=self.harness([fixtures.Submit("你留在宅邸。")],version=9).reviewed_director.director.legacy_contract_runner
        first=legacy.run(self.execution)
        new=self.harness([],version=9).reviewed_director.director
        self.assertEqual(new.run(self.execution).profile,first.profile)
        self.assertEqual(self.model.calls,0)


class NarratorToolContractTests(unittest.TestCase):
    def setup_fixture(self):
        from tests import test_narration_runner as fixtures
        self.db,self.owner,self.player,self.other,self.execution,self.receipt=fixtures.memory_context()
        self.contexts=fixtures.NarrationContextManager(self.db.work)
        frame=self.contexts.build(self.execution.claim,character_ids=("actor-a",))
        return fixtures, frame.data["current_approved_disclosures"][0]

    def test_narrator_separates_invalid_arguments_from_unavailable_history(self):
        fixtures,approved=self.setup_fixture()
        model=fixtures.ScriptedDirectorModel([call("narration_history",{"limit":31},"wrong-limit"),
                                             {"content":approved["text"]}],database=self.db)
        reviewer=fixtures.ScriptedDirectorModel([fixtures.verdict(approved["ref"])],database=self.db)
        runner=fixtures.NarrationRunner(self.db.work,model,reviewer,render_mode="model_rewrite",contract_guidance=True)
        self.assertEqual(runner.run(self.execution).status,"completed")
        error=json.loads(model.requests[1][-1]["content"])
        self.assertEqual(error["code"],"invalid_tool_arguments")
        self.assertIn({"path":["limit"],"type":"less_than_equal"},error["issues"])

    def test_completed_old_narration_keeps_original_profile_on_recovery(self):
        fixtures,approved=self.setup_fixture()
        model=fixtures.ScriptedDirectorModel([],database=self.db)
        reviewer=fixtures.ScriptedDirectorModel([],database=self.db)
        old_runner=fixtures.NarrationRunner(self.db.work,model,reviewer)
        old=old_runner.run(self.execution)
        new_runner=fixtures.NarrationRunner(self.db.work,model,reviewer,contract_guidance=True)
        self.assertEqual(new_runner.run(self.execution),old)

    def test_narrator_internal_validation_does_not_request_argument_repair(self):
        fixtures,approved=self.setup_fixture()
        model=fixtures.ScriptedDirectorModel([call("narration_history",{},"read"),{"content":approved["text"]}],database=self.db)
        reviewer=fixtures.ScriptedDirectorModel([fixtures.verdict(approved["ref"])],database=self.db)
        runner=fixtures.NarrationRunner(self.db.work,model,reviewer,render_mode="model_rewrite",contract_guidance=True)
        try:ModelRuntimeRecordQuery(collection="PRIVATE_VALUE",record_id="private")
        except ValidationError as error:invalid=error
        with patch.object(runner.contexts,"invoke",side_effect=invalid):
            self.assertEqual(runner.run(self.execution).status,"completed")
        payload=json.loads(model.requests[1][-1]["content"])
        self.assertEqual(payload["code"],"tool_contract_mismatch")
        self.assertNotIn("PRIVATE_VALUE",json.dumps(payload))


class ReviewerToolContractTests(unittest.TestCase):
    def fixture(self):
        from tests import test_semantic_reviewer as fixtures
        owner=fixtures.SemanticReviewTests();owner.setUp()
        return fixtures,owner

    def test_review_read_feedback_targets_public_field(self):
        fixtures,owner=self.fixture()
        model=fixtures.ScriptedDirectorModel([call("runtime_history",{"limit":51},"bad"),
                                             fixtures.review_reply()],database=owner.db)
        runner=fixtures.SemanticReviewer(owner.db.work,model,contract_guidance=True)
        self.assertEqual(runner.review(owner.execution,owner.context,owner.proposal).result.verdict,"approve")
        feedback=json.loads(model.requests[1][-1]["content"])
        self.assertEqual(feedback["validation_stage"],"public_arguments")
        self.assertIn({"path":["limit"],"type":"less_than_equal"},feedback["issues"])

    def test_old_review_profile_is_reused_without_new_model_call(self):
        fixtures,owner=self.fixture()
        model=fixtures.ScriptedDirectorModel([fixtures.review_reply()],database=owner.db)
        old=fixtures.SemanticReviewer(owner.db.work,model)
        result=old.review(owner.execution,owner.context,owner.proposal)
        new=fixtures.SemanticReviewer(owner.db.work,model,contract_guidance=True)
        self.assertEqual(new.review(owner.execution,owner.context,owner.proposal),result)
        self.assertEqual(model.calls,1)
