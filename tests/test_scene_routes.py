"""Synthetic route/commit/recovery checks; no models, SQL or player-room writes."""
import json
import unittest
from hashlib import sha256

from pydantic import ValidationError

from src_test.domain.scenario.models import SceneScenarioPackage
from src_test.domain.scenario.preparation import digest
from src_test.domain.scenario.releases import ConfirmedScenario
from src_test.domain.scenario.session_copy import COPY_KEY, SessionScenarioCopy
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.scene_names import SceneNameRejected
from src_test.service.harness.scene_routes import find_path, query_route, remote_directory
from src_test.service.harness.short_tools import FindSceneRoute, RoutedSceneSettlement
from src_test.service.memory_service import MemoryReader
from src_test.service.scenario_copy_service import ScenarioCopyService
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.scene_mode_fixtures import scene_bundle, scene_execution, scene_opening
from tests.test_director_actions import call
from tests.review_fixtures import review_reply
from tests.test_investigation_orders import settings


def three_scene_bundle():
    old = scene_bundle()
    data = old.definition.model_dump(mode="json")
    data['entities'].append({'id':'loc_z','kind':'location','name':'丙地','description':'A destination not yet visited.','source_refs':['quote']})
    data['scenes']['loc_z'] = {**data['scenes']['loc_y'], 'title':'丙地', 'entry_condition':'需持有本局已经确认的许可。'}
    data['scenes']['loc_y']['exit_condition'] = '道路保持畅通。'
    data['connections'].append({'origin':'loc_y','destination':'loc_z','travel_requirement':'沿现有道路前往。','source_refs':['quote']})
    definition = SceneScenarioPackage.model_validate(data)
    confirmation = old.confirmation.model_copy(update={'package_content_sha256':digest(data),
        'package_file_sha256':sha256(json.dumps(data,ensure_ascii=False).encode()).hexdigest()})
    return ConfirmedScenario(definition=definition,confirmation=confirmation,sources=old.sources)


def opening(f):
    value = scene_opening(f).model_dump(mode='json')
    value['world']['location_ids'].append('loc_z')
    return type(scene_opening(f)).model_validate(value)


class SubmitReturnedRoute:
    def __init__(self, target='丙地', ref=None):
        self.target, self.ref = target, ref

    def for_messages(self, messages):
        ref = self.ref
        if ref is None:
            for message in reversed(messages):
                if message['role'] == 'tool':
                    packet = json.loads(message['content'])
                    if packet.get('status') == 'ok' and 'route_ref' in packet.get('result', {}):
                        ref = packet['result']['route_ref']; break
        return call('propose_turn', {'settlement': {'facts':'沿已确认路线实际前往指定地点。',
            'scene_after':self.target, 'route_ref':ref}, 'reply':'调查员沿道路抵达本次实际结束地点。','evidence':['quote']},key='submit-route')


class SceneRouteTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.f = NewOpeningRoom(self.db.work, bundle=three_scene_bundle(), spec_factory=opening)
        self.addCleanup(self.f.client.close)
        self.f.prepare()
        response = self.f.initialize()
        self.assertEqual(response.status_code,200,response.text)

    def known_scenes(self, *scene_ids):
        # Trusted test fixture: actual past visits, never inferred from narrative.
        with self.db.work() as work:
            reader = MemoryReader(work,work.sessions.get(self.f.room))
            value = ScenarioCopyService.with_visits(work,self.f.room,reader.scene_copy,scene_ids)
            row = work.states.get(self.f.room,'director',COPY_KEY)
            work.states.put(self.f.room,'director',COPY_KEY,value.model_dump(mode='json'),expected_version=row.version)
            work.commit()

    def known_middle(self):
        self.known_scenes('loc_y')

    def frame(self, execution):
        contexts = ContextManager(self.db.work)
        return contexts, contexts.build(execution.claim,include_scene_connections=True,include_scene_routes=True,
                                       visited_scene_routes_only=True)

    @staticmethod
    def conditions(ids=('loc_x','loc_z')):
        return {'content':json.dumps({'evaluations':[{'scene_id':key,'entry_condition':'无条件进入',
            'exit_condition':'无条件离开','reason':'本轮实际行程后的条件。','source_refs':['quote']} for key in ids]},ensure_ascii=False)}

    def harness(self, replies, *, condition_replies=None, version=35):
        from src_test.adapter.runtime_services import assemble_harness
        director = ScriptedDirectorModel(replies,database=self.db)
        raw=json.loads(review_reply('approve')['content']);raw.pop('issues',None);raw.pop('evidence',None)
        reviewer = ScriptedDirectorModel([{'content':json.dumps(raw,ensure_ascii=False)}],database=self.db)
        condition = ScriptedDirectorModel(condition_replies or [self.conditions()],database=self.db)
        runtime = assemble_harness(self.db.work,settings(),director_model=director,review_model=reviewer,
            condition_model=condition,narration_model=ScriptedDirectorModel([]),output_model=ScriptedDirectorModel([]),
            director_semantic_version=version)
        return runtime,director,reviewer,condition

    def test_directory_includes_visited_remote_and_excludes_current_and_neighbors(self):
        self.known_scenes('loc_y','loc_z')
        execution = scene_execution(self.f)
        _, frame = self.frame(execution)
        self.assertEqual(frame.data['room_material_directory']['cross_scene_destinations'],
                         ['丙地｜A destination not yet visited.'])
        with self.db.work() as work:
            copy=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy
            self.assertTrue(copy.decomposition.scenes['loc_z'].visited)

    def test_unvisited_remote_is_omitted_even_when_full_scene_difference_is_nonempty(self):
        self.known_middle();execution=scene_execution(self.f)
        _,frame=self.frame(execution)
        directory=frame.data['room_material_directory']
        self.assertNotIn('cross_scene_destinations',directory)
        self.assertNotIn('cross_scene_visited_only',directory)
        self.assertTrue(any('乙地' in line for line in directory['connected_scenes']))

    def test_legacy_v33_directory_keeps_its_original_scope(self):
        execution=scene_execution(self.f)
        frame=ContextManager(self.db.work).build(execution.claim,include_scene_connections=True,include_scene_routes=True)
        self.assertEqual(frame.data['room_material_directory']['cross_scene_destinations'],
                         ['丙地｜A destination not yet visited.'])
        self.assertNotIn('cross_scene_visited_only',frame.data['room_material_directory'])

    def test_visited_directory_prompt_matches_actual_scope(self):
        from src_test.service.harness.input_sections import director_input
        from src_test.service.harness.semantic_view import director_view
        from src_test.service.harness.compact_input import compact_view
        from src_test.service.harness.material_view import material_packet
        self.known_scenes('loc_z');execution=scene_execution(self.f);_,frame=self.frame(execution)
        packet=material_packet(frame,compact_view(director_view(frame)))
        packet['room_material_directory']=frame.data['room_material_directory']
        text=director_input(packet,None,semantic=True)
        self.assertIn('本目录只列已访问且非当前、非邻接的场景',text)
        self.assertNotIn('目录存在不表示已访问',text)

    def test_empty_directory_omits_entire_header(self):
        from src_test.service.harness.input_sections import director_input
        from src_test.service.harness.semantic_view import director_view
        from src_test.service.harness.compact_input import compact_view
        from src_test.service.harness.material_view import material_packet
        f=NewOpeningRoom(self.db.work,bundle=scene_bundle(),spec_factory=scene_opening)
        self.addCleanup(f.client.close);f.prepare();self.assertEqual(f.initialize().status_code,200)
        execution=scene_execution(f);_,frame=self.frame(execution)
        self.assertNotIn('cross_scene_destinations',frame.data['room_material_directory'])
        packet=material_packet(frame,compact_view(director_view(frame)))
        packet['room_material_directory']=frame.data['room_material_directory']
        self.assertNotIn('## 可跨越访问的场景',director_input(packet,None,semantic=True))

    def test_unvisited_intermediate_is_rejected_without_recording_visit(self):
        execution=scene_execution(self.f);contexts,frame=self.frame(execution)
        with self.assertRaises(SceneNameRejected) as caught:query_route(contexts,execution.claim,frame.binding,'丙地')
        self.assertEqual(caught.exception.code,'scene_route_not_found')
        with self.db.work() as work:
            self.assertFalse(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.decomposition.scenes['loc_y'].visited)

    def test_query_returns_every_segments_current_conditions_without_mutation(self):
        self.known_middle();execution=scene_execution(self.f);contexts,frame=self.frame(execution)
        with self.db.work() as work:before=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.content_hash
        _,data=query_route(contexts,execution.claim,frame.binding,'丙地')
        self.assertEqual(data['path'],['甲地','乙地','丙地'])
        self.assertEqual(data['segments'][1]['exit_condition'],'道路保持畅通。')
        self.assertEqual(data['segments'][1]['entry_condition'],'需持有本局已经确认的许可。')
        with self.db.work() as work:
            self.assertEqual(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.content_hash,before)
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')

    def test_tool_schema_uses_only_exact_scene_name(self):
        with self.assertRaises(ValidationError):FindSceneRoute.model_validate({'scene_name':'丙地','origin':'甲地'})
        self.assertIn('route_ref',RoutedSceneSettlement.model_json_schema()['properties'])

    def test_director_commits_full_route_but_updates_only_endpoint_conditions(self):
        self.known_middle();execution=scene_execution(self.f)
        h,d,r,c=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute()])
        result=h.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(2,1,1))
        self.assertIn('第2段：乙地 → 丙地',r.requests[0][-1]['content'])
        self.assertIn('道路保持畅通。',r.requests[0][-1]['content'])
        self.assertIn('需持有本局已经确认的许可。',r.requests[0][-1]['content'])
        payload=json.loads(c.requests[0][-1]['content'])
        self.assertEqual(set(payload['scenes']),{'loc_x','loc_z'})
        self.assertNotIn('actual_scene_path',payload)
        self.assertIn('evaluations恰好两项',c.requests[0][0]['content'])
        self.assertEqual([s['to_location_id'] for s in payload['approved_steps'] if s['kind']=='move_character'],['loc_y','loc_z'])
        with self.db.work() as work:
            reader=MemoryReader(work,work.sessions.get(self.f.room))
            self.assertTrue(all(s.visited for s in reader.scene_copy.decomposition.scenes.values()))
            self.assertEqual({e.scene_id for e in reader.scene_copy.audits[-1].evaluations},{'loc_x','loc_z'})
            self.assertEqual(reader.scene_copy.decomposition.scenes['loc_y'].exit_condition,'道路保持畅通。')
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_z')
            self.assertNotIn('visited',reader.release.bundle.definition.scenes['loc_z'].model_dump(mode='json'))

    def test_partial_route_only_visits_and_evaluates_actual_prefix(self):
        self.known_middle();execution=scene_execution(self.f)
        h,_,r,c=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute('乙地')],
                            condition_replies=[self.conditions(('loc_x','loc_y'))])
        result=h.reviewed_director.run(execution);self.assertEqual(result.status,'completed',result.model_dump())
        self.assertNotIn('第2段：',r.requests[0][-1]['content'])
        self.assertEqual(set(json.loads(c.requests[0][-1]['content'])['scenes']),{'loc_x','loc_y'})
        with self.db.work() as work:self.assertFalse(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.decomposition.scenes['loc_z'].visited)

    def test_forged_route_cannot_move_character(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        self.known_middle();execution=scene_execution(self.f)
        h,d,r,c=self.harness([SubmitReturnedRoute(ref='route-forged'), DirectorModelUnavailable()])
        result=h.reviewed_director.run(execution)
        self.assertNotEqual(result.status,'completed')
        self.assertEqual((r.calls,c.calls),(0,0))
        with self.db.work() as work:self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')

    def test_extra_middle_condition_stops_before_any_movement_and_recovery_reuses_review(self):
        self.known_middle();execution=scene_execution(self.f)
        h,d,r,c=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute()],
            condition_replies=[self.conditions(('loc_x','loc_y','loc_z')),self.conditions()])
        result=h.reviewed_director.run(execution);self.assertEqual(result.status,'review_unavailable')
        with self.db.work() as work:
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')
            self.assertFalse(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.decomposition.scenes['loc_z'].visited)
        result=h.reviewed_director.run(execution);self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(2,1,2))

    def test_direct_neighbor_needs_no_route_query(self):
        execution=scene_execution(self.f)
        h,d,r,c=self.harness([call('propose_turn',{'settlement':{'facts':'调查员实际抵达乙地。','scene_after':'乙地'},
            'reply':'你抵达乙地。','evidence':['quote']})],condition_replies=[self.conditions(('loc_x','loc_y'))])
        result=h.reviewed_director.run(execution);self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(1,1,1))
        with self.db.work() as work:
            scenes=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.decomposition.scenes
            self.assertTrue(scenes['loc_y'].visited);self.assertFalse(scenes['loc_z'].visited)

    def test_route_reference_survives_director_interruption(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        from src_test.service.harness.director_runner import work_id
        self.known_middle();execution=scene_execution(self.f)
        old,d,_,_=self.harness([call('find_scene_route',{'scene_name':'丙地'}),DirectorModelUnavailable()])
        failed=old.reviewed_director.director.run(execution)
        self.assertEqual((failed.status,failed.reserved_calls),('failed',2))
        with self.db.work() as work:
            routes=work.states.get(self.f.room,'director',work_id(execution.claim.turn_id)).payload['scene_routes']
        current,model,r,c=self.harness([SubmitReturnedRoute(ref=next(iter(routes)))])
        result=current.reviewed_director.run(execution,retry_failed=True)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,model.calls,r.calls,c.calls),(2,1,1,1))
        with self.db.work() as work:
            row=work.states.get(self.f.room,'director',work_id(execution.claim.turn_id))
            self.assertEqual(row.payload['reserved_calls'],3)
            self.assertEqual(row.payload['scene_routes'],routes)

    def test_v35_reuses_v31_candidate_and_original_review_profile(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        from src_test.service.harness.semantic_reviewer import review_work_id
        execution=scene_execution(self.f)
        old,_,prior_review,_=self.harness([call('propose_turn',{'settlement':{'facts':'调查员实际抵达乙地。','scene_after':'乙地'},
            'reply':'你抵达乙地。','evidence':['quote']})],version=31)
        candidate=old.reviewed_director.director.run(execution)
        self.assertEqual(candidate.status,'draft_ready')
        self.assertEqual(candidate.staged_proposal.scene_path,())
        prior_review.replies=[DirectorModelUnavailable()]
        self.assertEqual(old.reviewed_director.run(execution).status,'review_unavailable')
        with self.db.work() as work:
            prior_profile=work.states.get(self.f.room,'director',review_work_id(execution.claim.turn_id)).payload['profile']
        current,d,r,c=self.harness([],condition_replies=[self.conditions(('loc_x','loc_y'))])
        result=current.reviewed_director.run(execution,retry_failed=True)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(0,1,1))
        with self.db.work() as work:
            saved=work.states.get(self.f.room,'director',review_work_id(execution.claim.turn_id)).payload
            self.assertEqual(saved['profile'],prior_profile)
            self.assertEqual(saved['reserved_calls'],2)
        self.assertNotIn('actual_scene_path',json.loads(c.requests[0][-1]['content']))
        self.assertIn('本轮场景转换',r.requests[0][-1]['content'])
        self.assertNotIn('本轮连续场景转换',r.requests[0][-1]['content'])

    def test_v34_resumes_failed_v33_with_original_prompt_and_directory(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        execution=scene_execution(self.f)
        old,prior_model,_,_=self.harness([DirectorModelUnavailable()],version=33)
        failed=old.reviewed_director.director.run(execution)
        self.assertEqual(failed.status,'failed')
        current,model,_,_=self.harness([call('propose_turn',{'settlement':{'facts':'调查员实际抵达乙地。','scene_after':'乙地'},
            'reply':'你抵达乙地。','evidence':['quote']})],condition_replies=[self.conditions(('loc_x','loc_y'))],version=34)
        runner=current.reviewed_director.director
        self.assertNotEqual(runner.profile,failed.profile)
        self.assertEqual(runner.legacy_scene_runners[0].profile,failed.profile)
        resumed=runner.run(execution,retry_failed=True)
        self.assertEqual((resumed.status,resumed.reserved_calls),('draft_ready',2))
        self.assertEqual(resumed.profile,failed.profile)
        self.assertEqual(model.requests[0],prior_model.requests[0])

    def test_review_revision_commits_neither_movement_nor_visits(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        self.known_middle();execution=scene_execution(self.f)
        h,_,r,c=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute(),DirectorModelUnavailable()])
        r.replies=[{'content':json.dumps({'verdict':'revise','feedback':'本版缺少目的地许可，请补充依据或停在实际地点。'})}]
        result=h.reviewed_director.run(execution)
        self.assertNotEqual(result.status,'completed');self.assertEqual(c.calls,0)
        with self.db.work() as work:
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')
            self.assertFalse(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.decomposition.scenes['loc_z'].visited)

    def test_endpoint_output_cannot_replace_final_destination_with_middle_scene(self):
        self.known_middle();execution=scene_execution(self.f)
        h,d,r,c=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute()],
            condition_replies=[self.conditions(('loc_x','loc_y')),self.conditions()])
        self.assertEqual(h.reviewed_director.run(execution).status,'review_unavailable')
        with self.db.work() as work:
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')
        self.assertEqual(h.reviewed_director.run(execution).status,'completed')
        self.assertEqual((d.calls,r.calls,c.calls),(2,1,2))

    def test_v35_restores_failed_v34_condition_work_with_its_original_scope(self):
        from src_test.service.harness.scene_condition_agent import work_id as condition_work_id
        self.known_middle();execution=scene_execution(self.f)
        old,_,_,_=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute()],
            condition_replies=[self.conditions()],version=34)
        self.assertEqual(old.reviewed_director.run(execution).status,'review_unavailable')
        with self.db.work() as work:
            prior=work.states.get(self.f.room,'director',condition_work_id(execution.claim.turn_id)).payload
        current,d,r,c=self.harness([],condition_replies=[self.conditions(('loc_x','loc_y','loc_z'))])
        result=current.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(0,0,1))
        payload=json.loads(c.requests[0][-1]['content'])
        self.assertEqual(payload['actual_scene_path'],['loc_x','loc_y','loc_z'])
        with self.db.work() as work:
            saved=work.states.get(self.f.room,'director',condition_work_id(execution.claim.turn_id)).payload
            self.assertEqual(saved['profile'],prior['profile']);self.assertEqual(saved['reserved_calls'],2)
            self.assertEqual(len(MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.audits[-1].evaluations),3)

    def test_v35_keeps_saved_v34_review_and_condition_scope_before_first_condition_call(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        self.known_middle();execution=scene_execution(self.f)
        old,_,review,_=self.harness([call('find_scene_route',{'scene_name':'丙地'}),SubmitReturnedRoute()],version=34)
        review.replies=[DirectorModelUnavailable()]
        self.assertEqual(old.reviewed_director.run(execution).status,'review_unavailable')
        current,d,r,c=self.harness([],condition_replies=[self.conditions(('loc_x','loc_y','loc_z'))])
        result=current.reviewed_director.run(execution,retry_failed=True)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(0,1,1))
        self.assertIn('actual_scene_path',json.loads(c.requests[0][-1]['content']))

    def test_new_profiles_use_saved_user_text_and_original_two_scene_condition_prompt(self):
        from pathlib import Path
        h,_,_,_=self.harness([])
        prompts=Path('src_test/service/harness/prompts')
        self.assertTrue(h.reviewed_director.director.prompt.endswith((prompts/'director_scene_routes_user.md').read_text(encoding='utf-8').strip()))
        self.assertTrue(h.reviewed_director.reviewer.prompt.endswith((prompts/'review_scene_routes_user.md').read_text(encoding='utf-8').strip()))
        self.assertEqual(h.reviewed_director.condition_agent.prompt,(prompts/'scene_condition_agent_v2.md').read_text(encoding='utf-8'))
        self.assertNotIn('find_scene_routeh',h.reviewed_director.director.prompt)
        self.assertTrue(h.reviewed_director.condition_agent.endpoint_only)

    def test_new_same_scene_turn_does_not_request_two_identical_endpoint_results(self):
        execution=scene_execution(self.f)
        h,d,r,c=self.harness([call('propose_turn',{'settlement':{'facts':'调查员留在甲地整理已有信息。','scene_after':'甲地'},
            'reply':'你仍在甲地。','evidence':['quote']})])
        result=h.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((d.calls,r.calls,c.calls),(1,1,0))
        with self.db.work() as work:
            copy=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy
            self.assertEqual(copy.audits,())
            self.assertFalse(copy.decomposition.scenes['loc_y'].visited)
            self.assertFalse(copy.decomposition.scenes['loc_z'].visited)

    def test_old_copy_serialization_stays_identical_without_visited(self):
        with self.db.work() as work:data=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy.model_dump(mode='json')
        for scene in data['decomposition']['scenes'].values():scene.pop('visited')
        self.assertEqual(SessionScenarioCopy.model_validate(data).model_dump(mode='json'),data)

    def test_legacy_visits_use_saved_positions_and_receipts_only(self):
        from types import SimpleNamespace
        with self.db.work() as work:
            copy=MemoryReader(work,work.sessions.get(self.f.room)).scene_copy
            state=work.states.get(self.f.room,'character',self.f.character)
        data=copy.model_dump(mode='json')
        for scene in data['decomposition']['scenes'].values():scene.pop('visited')
        old=SessionScenarioCopy.model_validate(data)
        history=[SimpleNamespace(payload={'record_type':'settlement_receipt','proposal':{'steps':[
            {'kind':'move_character','from_location_id':'loc_y','to_location_id':'loc_x'}]}}),
            SimpleNamespace(payload={'record_type':'occurrence','description':'已读丙地资料并准备前往。','proposal':{'steps':[
                {'kind':'move_character','from_location_id':'loc_y','to_location_id':'loc_z'}]}})]
        self.assertEqual(ScenarioCopyService.visited_from_records(old,(state,),history),{'loc_x','loc_y'})
        self.assertEqual(old.model_dump(mode='json'),data)

    def test_changed_copy_invalidates_queried_route(self):
        from types import SimpleNamespace
        from src_test.service.harness.scene_connections import read_connections
        from src_test.service.harness.scene_routes import selected_path
        from src_test.service.harness.short_tools import SubmitRoutedSceneSettlement
        self.known_middle();execution=scene_execution(self.f);contexts,frame=self.frame(execution)
        bound,data=query_route(contexts,execution.claim,frame.binding,'丙地')
        record=SimpleNamespace(scene_routes={data['route_ref']:bound},character_id=self.f.character,session_id=self.f.room)
        request=SubmitRoutedSceneSettlement.model_validate({'settlement':{'facts':'实际抵达丙地。','scene_after':'丙地','route_ref':data['route_ref']},
            'reply':'你抵达丙地。','evidence':['quote']})
        with self.db.work() as work:
            reader=MemoryReader(work,work.sessions.get(self.f.room))
            topology=read_connections(work,self.f.room,reader.release.bundle,('loc_x','loc_y','loc_z'))
            changed=reader.scene_copy.model_copy(update={'revision':reader.scene_copy.revision+1})
            with self.assertRaises(SceneNameRejected) as caught:
                selected_path(work,frame,record,request,SimpleNamespace(scene_copy=changed),'loc_x','loc_z',topology,{})
            self.assertEqual(caught.exception.code,'scene_route_stale_or_not_read')

    def test_directed_paths_and_cycles_terminate(self):
        from src_test.domain.game.scene_connections import SceneConnections
        graph=SceneConnections(bundle_hash='a'*64,connections=[{'origin':a,'destination':b,'condition':'无要求','source_refs':['quote']}
            for a,b in [('loc_x','loc_y'),('loc_y','loc_x')]])
        with self.assertRaises(SceneNameRejected):find_path(graph,'loc_x','loc_z',{'loc_x','loc_y'})


if __name__ == '__main__':unittest.main()
