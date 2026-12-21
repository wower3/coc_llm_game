"""Real service contracts, source isolation and event ordering for scene mode."""
from src_test.service.harness.versions import CURRENT_DIRECTOR_VERSION
import unittest
from pydantic import ValidationError
from src_test.domain.game.constraints import ConstraintLedger
from src_test.domain.game.memory import OccurrenceInput
from src_test.domain.game.settlement import ConstraintViolation
from src_test.domain.game.storage import VersionConflict
from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.session_copy import SceneConditionResult
from src_test.service.memory_service import MemoryReader
from src_test.service.scenario_copy_service import ScenarioCopyService
from src_test.service.runtime_history import read_history,rebuild_history
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.scene_mode_fixtures import scene_bundle,scene_opening,scene_execution


class SceneModeContracts(unittest.TestCase):
    def test_package_has_no_global_phase_and_rejects_old_phase_input(self):
        package=scene_bundle().definition
        self.assertNotIn("phases",package.model_dump(mode="json"))
        self.assertNotIn("phases",package.model_json_schema()["properties"])
        with self.assertRaises(ValidationError):
            SceneScenarioPackage.model_validate({**package.model_dump(),"phases":[]})

    def test_event_constraints_remain_without_phase_initialization(self):
        ledger=ConstraintLedger(scene_bundle().definition)
        def event(key):return OccurrenceInput(event_id=key,definition_id=key,category="observation",
            description="Synthetic observed event.",evidence=[{"kind":"source_excerpt","id":"quote"}])
        with self.assertRaises(ConstraintViolation) as rejected:ledger.occurrence(event("event_two"))
        self.assertEqual(rejected.exception.code,"missing_event_predecessor")
        ledger.occurrence(event("event_one"));ledger.occurrence(event("event_two"))
        with self.assertRaises(ConstraintViolation):ledger.occurrence(event("event_two"))

    def test_scene_sources_and_route_references_are_validated(self):
        base=scene_bundle().definition.model_dump(mode="json")
        base["connections"][0]["destination"]="missing"
        with self.assertRaises(ValidationError):SceneScenarioPackage.model_validate(base)


class SceneModeOpening(unittest.TestCase):
    def setUp(self):
        self.db=MemoryDatabase();self.f=NewOpeningRoom(self.db.work,bundle=scene_bundle(),spec_factory=scene_opening)
        self.addCleanup(self.f.client.close)

    def test_public_opening_creates_full_copy_without_phase_state_and_replays(self):
        f=self.f;f.prepare();response=f.initialize();self.assertEqual(response.status_code,200,response.text)
        with self.db.work() as work:
            session=work.sessions.get(f.room);reader=MemoryReader(work,session)
            self.assertIsNone(work.states.get(f.room,"progress","current"))
            self.assertNotIn("confirmed_phase_id",reader.snapshot().model_dump())
            copy_data = reader.scene_copy.decomposition.model_dump(mode="json")
            self.assertTrue(copy_data["scenes"]["loc_x"].pop("visited"))
            self.assertFalse(copy_data["scenes"]["loc_y"].pop("visited"))
            self.assertEqual(copy_data, f.bundle.definition.model_dump(mode="json"))
            self.assertIsNot(reader.scene_copy.decomposition,f.bundle.definition)
            ledger,_=rebuild_history(reader,read_history(work,f.room),state_version=1)
            self.assertTrue(ledger.scene_mode)
        self.assertEqual(f.initialize().status_code,200)

    def test_condition_updates_cannot_mutate_source_and_stale_writes_fail(self):
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        with self.db.work() as work:
            reader=MemoryReader(work,work.sessions.get(f.room));copy=reader.scene_copy
            result=SceneConditionResult(evaluations=[
                {"scene_id":"loc_x","entry_condition":"需获得许可。","exit_condition":"无条件离开","reason":"The door was locked.","source_refs":["quote"]},
                {"scene_id":"loc_y","entry_condition":"无条件进入","exit_condition":"需获释。","reason":"The actor is detained.","source_refs":["quote"]}])
            updated=ScenarioCopyService.apply(work,f.room,reader.release,copy.content_hash,origin="loc_x",destination="loc_y",
                result=result,turn_id="synthetic-turn",proposal_hash="a"*64)
            self.assertEqual(updated.decomposition.scenes["loc_x"].entry_condition,"需获得许可。")
            self.assertEqual(f.bundle.definition.scenes["loc_x"].entry_condition,"无条件进入")
            with self.assertRaises(VersionConflict):ScenarioCopyService.apply(work,f.room,reader.release,copy.content_hash,
                origin="loc_x",destination="loc_y",result=result,turn_id="other-turn",proposal_hash="b"*64)

    def test_full_scene_context_and_material_read_do_not_depend_on_phase(self):
        from src_test.service.harness.context_manager import ContextManager
        from src_test.service.harness.semantic_view import director_view
        from src_test.service.harness.compact_input import compact_view
        from src_test.service.harness.material_view import material_packet
        from src_test.service.harness.input_sections import director_input
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);manager=ContextManager(self.db.work)
        frame=manager.build(execution.claim,include_scene_connections=True,include_turn_summaries=True,
                            include_tool_contract_guidance=True)
        self.assertNotIn("current_phase",frame.data["scenario_guide_not_history"])
        self.assertNotIn("confirmed_phase_id",frame.data["runtime_confirmed"]["progress"])
        packet=material_packet(frame,compact_view(director_view(frame)))
        packet["room_material_directory"]=frame.data["room_material_directory"]
        text=director_input(packet,None,semantic=True)
        self.assertIn("当前场景的离开条件：无条件离开",text)
        self.assertIn("乙地｜行程要求",text)
        result=manager.read_scenario_ref(execution.claim,frame.binding,"material",start=0,limit=1,after_match=-1,field=(),contract_guidance=True)
        self.assertEqual(result.data["range"]["text"],f.bundle.definition.excerpts[0].text)

    def harness(self, condition_replies, *, scene="乙地", version=31):
        import json
        if version == CURRENT_DIRECTOR_VERSION:
            from src_test.adapter.runtime_services import assemble_harness
        else:
            from history.harness.assembly import assemble_harness
        from tests.director_fixtures import ScriptedDirectorModel
        from tests.review_fixtures import review_reply
        from tests.test_director_actions import call
        from tests.test_investigation_orders import settings
        self.director_model=ScriptedDirectorModel([call("propose_turn",{"settlement":{"facts":"实际完成本轮行动。","scene_after":scene},
            "reply":"本轮有依据的主持正文。","evidence":["quote"]})],database=self.db)
        approved=json.loads(review_reply("approve")["content"]);approved.pop("issues");approved.pop("evidence")
        self.review_model=ScriptedDirectorModel([{"content":json.dumps(approved)}],database=self.db)
        self.condition_model=ScriptedDirectorModel(condition_replies,database=self.db)
        return assemble_harness(self.db.work,settings(),director_model=self.director_model,review_model=self.review_model,
            condition_model=self.condition_model,narration_model=ScriptedDirectorModel([]),output_model=ScriptedDirectorModel([]),
            director_semantic_version=version)

    @staticmethod
    def conditions():
        import json
        return {"content":json.dumps({"evaluations":[
            {"scene_id":"loc_x","entry_condition":"需获得许可。","exit_condition":"无条件离开","reason":"门已重新锁上。","source_refs":["quote"]},
            {"scene_id":"loc_y","entry_condition":"无条件进入","exit_condition":"无条件离开","reason":"到达后无额外限制。","source_refs":["quote"]}]},ensure_ascii=False)}

    def test_real_director_review_condition_services_commit_one_move(self):
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([self.conditions()])
        result=harness.reviewed_director.run(execution)
        self.assertEqual(result.status,"completed",result.model_dump())
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(1,1,1))
        self.assertIn('普通活动的可发挥细节',self.condition_model.requests[0][0]['content'])
        self.assertIn("甲地的离开条件：无条件离开",self.review_model.requests[0][-1]["content"])
        self.assertIn("乙地的进入条件：无条件进入",self.review_model.requests[0][-1]["content"])
        with self.db.work() as work:
            reader=MemoryReader(work,work.sessions.get(f.room))
            self.assertEqual(reader.scene_copy.decomposition.scenes["loc_x"].entry_condition,"需获得许可。")
            self.assertEqual(work.states.get(f.room,"character",f.character).payload["current"]["location_id"],"loc_y")
            self.assertEqual(reader.scene_copy.revision,1)

    def test_native_approved_text_reaches_audience_safe_outbox(self):
        from src_test.service.job_service import JobService,JobExecution,job_id
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([self.conditions()])
        result=harness.reviewed_director.run(execution);self.assertEqual(result.status,"completed")
        jobs=JobService(self.db.work)
        claim=jobs.claim(f.room,job_id(f.room,execution.claim.turn_id,"narration"),worker_id="scene-output",ttl_seconds=900)
        rendered=harness.narrator.run(JobExecution(jobs,claim));self.assertEqual(rendered.status,"completed")
        messages=list(self.db.data["outbox"].values());self.assertEqual(len(messages),1)
        self.assertEqual(messages[0].payload["text"],"本轮有依据的主持正文。")
        self.assertEqual(messages[0].audience,(f.player.user_id,))
        self.assertNotIn("entry_condition",messages[0].payload)

    def test_room_copies_and_full_source_remain_independent(self):
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        other=NewOpeningRoom(self.db.work,bundle=scene_bundle(),spec_factory=scene_opening)
        self.addCleanup(other.client.close);other.prepare();self.assertEqual(other.initialize().status_code,200)
        result=self.harness([self.conditions()]).reviewed_director.run(scene_execution(f))
        self.assertEqual(result.status,"completed")
        with self.db.work() as work:
            reader=MemoryReader(work,work.sessions.get(other.room))
            self.assertEqual(reader.scene_copy.revision,0)
            self.assertEqual(reader.scene_copy.decomposition.scenes["loc_x"].entry_condition,"无条件进入")
            self.assertEqual(reader.release.bundle.definition.scenes["loc_x"].entry_condition,"无条件进入")

    def test_invalid_condition_result_retries_only_dedicated_agent(self):
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([{"content":'{"evaluations":[]}'},self.conditions()])
        result=harness.reviewed_director.run(execution)
        self.assertEqual(result.status,"review_unavailable")
        with self.db.work() as work:
            self.assertEqual(work.states.get(f.room,"character",f.character).payload["current"]["location_id"],"loc_x")
            self.assertEqual(MemoryReader(work,work.sessions.get(f.room)).scene_copy.revision,0)
        result=harness.reviewed_director.run(execution)
        self.assertEqual(result.status,"completed",result.model_dump())
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(1,1,2))

    def test_job_stop_and_maintenance_restart_reuses_approved_candidate(self):
        from src_test.service.job_service import JobService,JobExecution
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([{"content":'{"evaluations":[]}'},self.conditions()])
        harness.director(execution,None)
        jobs=JobService(self.db.work);saved=jobs.get(f.room,execution.claim.job_id)
        self.assertEqual(saved.status,"failed")
        jobs.requeue_failed(f.room,saved.job_id,expected_revision=saved.revision)
        with self.db.work() as work:turn=work.turns.get(f.room,execution.claim.turn_id)
        claim=jobs.claim(f.room,saved.job_id,worker_id="replacement-worker",ttl_seconds=900,expected_turn_revision=turn.revision)
        harness.director(JobExecution(jobs,claim),None)
        self.assertEqual(jobs.get(f.room,saved.job_id).status,"succeeded")
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(1,1,2))

    def test_formal_harness_selects_scene_profile_from_bound_package(self):
        from history.harness.assembly import assemble_harness
        from tests.test_investigation_orders import settings
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);self.harness([self.conditions()])
        # 这条测的是“老版本遇到场景包被 scene_factory 拔到当前版”，所以必须钉在老版本上。
        harness=assemble_harness(self.db.work,settings(),director_model=self.director_model,review_model=self.review_model,
            condition_model=self.condition_model, director_semantic_version=30)
        self.assertIsNotNone(harness.scene_factory)
        harness.director(execution,None)
        self.assertIsNotNone(harness._scene_director)
        with self.db.work() as work:
            self.assertEqual(work.states.get(f.room,"character",f.character).payload["current"]["location_id"],"loc_y")

    def test_condition_failure_rolls_back_fact_location_and_copy_together(self):
        from unittest.mock import patch
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([self.conditions()])
        with self.db.work() as work:before=read_history(work,f.room)
        with patch.object(ScenarioCopyService,"apply",side_effect=VersionConflict("injected stale copy")):
            with self.assertRaises(VersionConflict):harness.reviewed_director.run(execution)
        with self.db.work() as work:
            self.assertEqual(read_history(work,f.room),before)
            self.assertEqual(work.states.get(f.room,"character",f.character).payload["current"]["location_id"],"loc_x")
            self.assertEqual(MemoryReader(work,work.sessions.get(f.room)).scene_copy.revision,0)
        result=harness.reviewed_director.run(execution)
        self.assertEqual(result.status,"completed",result.model_dump())
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(1,1,1))

    def test_no_movement_keeps_original_review_without_condition_call(self):
        f=self.f;f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);harness=self.harness([],scene="甲地")
        result=harness.reviewed_director.run(execution)
        self.assertEqual(result.status,"completed",result.model_dump())
        self.assertEqual(self.condition_model.calls,0)
        self.assertNotIn("## 本轮场景转换",self.review_model.requests[0][-1]["content"])
