"""Current candidate names, revision identity and version-pinned scene recovery."""
import json
import unittest

from src_test.domain.game.review import ReviewWork,ReviewUnavailable
from src_test.domain.game.director import DirectorModelUnavailable
from src_test.domain.game.settlement import SettlementProposal
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.review_items import render_candidate
from src_test.service.harness.scene_condition_agent import SceneConditionUnavailable,work_id as condition_work_id
from src_test.service.harness.semantic_reviewer import SemanticReviewer,review_work_id
from tests import test_scene_mode as fixtures
from tests.review_fixtures import review_context
from tests.scene_mode_fixtures import scene_execution
from tests.test_director_actions import call


class ReviewFPLabelsTests(unittest.TestCase):
    setUp=fixtures.SceneModeOpening.setUp
    harness=fixtures.SceneModeOpening.harness
    conditions=staticmethod(fixtures.SceneModeOpening.conditions)

    def start(self):
        self.f.prepare()
        self.assertEqual(self.f.initialize().status_code,200)
        return scene_execution(self.f)

    def test_current_review_has_generic_prompt_but_numbered_first_candidate(self):
        execution=self.start();h=self.harness([self.conditions()])
        result=h.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed')
        self.assertEqual(h.reviewed_director.reviewer.semantic_version,20)
        system,user=self.review_model.requests[0]
        self.assertIn('第 1 版',user['content'])
        self.assertIn('F1｜实际完成本轮行动。',user['content'])
        self.assertIn('P1 受众',user['content'])
        self.assertNotRegex(system['content'],r'\b[FP]1\b')
        self.assertIn('F 是供下轮续接',system['content'])
        self.assertEqual(system['content'].count('F 是供下轮续接'),1)
        self.assertIn('甲地的离开条件',user['content'])
        self.assertIn('乙地的进入条件',user['content'])

    def test_rejected_first_candidate_is_followed_by_f2_p2_with_unchanged_generic_prompt(self):
        execution=self.start();h=self.harness([self.conditions()])
        self.review_model.replies=[{'content':json.dumps({'verdict':'revise','feedback':'请修订事实与正文。'})},
                                  {'content':json.dumps({'verdict':'approve','summary':'修订一致。'})}]
        self.director_model.replies.append(call('propose_turn',{
            'settlement':{'facts':'修订后实际抵达乙地。','scene_after':'乙地'},
            'reply':'修订后你抵达乙地。','evidence':['quote']}))
        result=h.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed')
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(2,2,1))
        first,second=self.review_model.requests
        self.assertIn('第 1 版',first[-1]['content'])
        self.assertIn('第 2 版',second[-1]['content'])
        self.assertIn('F2｜修订后实际抵达乙地。',second[-1]['content'])
        self.assertIn('P2 受众',second[-1]['content'])
        self.assertEqual(first[0]['content'],second[0]['content'])
        self.assertNotRegex(second[0]['content'],r'\b[FP][0-9]+\b')
        self.assertNotIn('F1｜实际完成本轮行动。',second[-1]['content'])
        director_feedback='\n'.join(m['content'] for m in self.director_model.requests[1]
                                    if m.get('role')=='user' and '独立审阅退回本轮候选' in m['content'])
        self.assertIn('F1｜实际完成本轮行动。',director_feedback)
        self.assertIn('P1 受众',director_feedback)

    def resume_old_condition(self, *, cached, version=17, legacy_condition_prompt=False):
        execution=self.start();old=self.harness([self.conditions()] if cached else [{'content':'{}'}])
        current=old.reviewed_director.reviewer
        legacy=SemanticReviewer(self.db.work,self.review_model,limits=current.limits,contexts=current.contexts,
            runtime_budget=current.runtime_budget,semantic_view=True,semantic_version=version)
        previous=current.pre_free_play_profile if version==19 else current.pre_plain_labels_profile if version==17 else current.pre_numbered_labels_profile
        self.assertEqual(previous,legacy.profile)
        old.reviewed_director.reviewer=legacy
        old_agent=old.reviewed_director.condition_agent.for_approval_profile(digest(legacy.profile.model_dump(mode='json')))
        if legacy_condition_prompt:
            old_agent.prompt=old_agent.legacy_prompt
            old_agent.profile=old_agent.legacy_profile
        candidate=old.reviewed_director.director.run(execution).staged_proposal
        context=review_context(self.db.work,execution,candidate)
        approval=legacy.review(execution,context,candidate)
        bound=old_agent.bind(execution)
        if cached:bound.evaluate(context,candidate,approval.decision)
        else:
            with self.assertRaises(SceneConditionUnavailable):bound.evaluate(context,candidate,approval.decision)
        self.assertIn('F1｜' if version in (17,19) else 'F｜',self.review_model.requests[0][-1]['content'])
        resumed=self.harness([] if cached else [self.conditions()])
        result=resumed.reviewed_director.run(execution)
        self.assertEqual(result.status,'completed',result.model_dump())
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(0,0,0 if cached else 1))
        if legacy_condition_prompt and not cached:
            self.assertEqual(self.condition_model.requests[0][0]['content'].split('\nJSON Schema:\n')[0],old_agent.legacy_prompt)
        with self.db.work() as work:
            review=ReviewWork.model_validate(work.states.get(self.f.room,'director',review_work_id(execution.claim.turn_id)).payload)
            condition=work.states.get(self.f.room,'director',condition_work_id(execution.claim.turn_id)).payload
        self.assertEqual(review.profile,legacy.profile)
        self.assertEqual(condition['profile'],old_agent.profile)

    def test_cached_legacy_approval_and_condition_commit_without_model_repetition(self):
        self.resume_old_condition(cached=True)

    def test_legacy_condition_failure_retries_only_conditions_with_its_original_profile(self):
        self.resume_old_condition(cached=False)

    def test_review_18_condition_recovery_preserves_its_plain_labels_and_profile(self):
        self.resume_old_condition(cached=False,version=18)

    def test_saved_original_condition_prompt_failure_retries_with_original_prompt_and_counters(self):
        self.resume_old_condition(cached=False,version=19,legacy_condition_prompt=True)
        with self.db.work() as work:
            conditions=[row.payload for row in work.states.list(self.f.room,'director') if row.entity_id.startswith('scene-condition-')]
        self.assertEqual(conditions[0]['reserved_calls'],2)

    def test_saved_original_condition_result_commits_without_new_model_calls(self):
        self.resume_old_condition(cached=True,version=19,legacy_condition_prompt=True)

    def test_unrecognized_condition_profile_cannot_reuse_approval_or_reset_usage(self):
        execution=self.start();harness=self.harness([{'content':'{}'},self.conditions()])
        self.assertEqual(harness.reviewed_director.run(execution).status,'review_unavailable')
        key=condition_work_id(execution.claim.turn_id)
        with self.db.work() as work:
            row=work.states.get(self.f.room,'director',key)
            payload={**row.payload,'profile':'f'*64}
            work.states.put(self.f.room,'director',key,payload,expected_version=row.version);work.commit()
        result=harness.reviewed_director.run(execution)
        self.assertEqual((result.status,result.error_code),('review_unavailable','scene_condition_inputs_or_profile_changed'))
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(1,1,1))
        with self.db.work() as work:
            self.assertEqual(work.states.get(self.f.room,'director',key).payload['reserved_calls'],1)
            self.assertEqual(work.states.get(self.f.room,'character',self.f.character).payload['current']['location_id'],'loc_x')

    def test_multiple_audiences_remain_distinguishable_and_legacy_rendering_is_unchanged(self):
        proposal=SettlementProposal(proposal_id='synthetic-labels',expected_state_version=0,fact_summary='拟结算事实。',
            disclosures=[{'text':'甲的正文。','character_ids':['a'],'context_basis':'current_turn'},
                         {'text':'乙的正文。','character_ids':['b'],'context_basis':'current_turn'}])
        current=render_candidate(proposal,{'a':'甲','b':'乙'},grouped=True,compact=True,shared=True,plain_labels=True)
        self.assertEqual(current['ordered_steps'],['F｜拟结算事实。'])
        self.assertTrue(current['player_text'][0].startswith('P1 受众 甲'))
        self.assertTrue(current['player_text'][1].startswith('P2 受众 乙'))
        old=render_candidate(proposal,{},grouped=True,compact=True,shared=True)
        self.assertEqual(old['ordered_steps'],['F1｜拟结算事实。'])
        numbered=render_candidate(proposal,{'a':'甲','b':'乙'},grouped=True,compact=True,shared=True,candidate_version=2)
        self.assertEqual(numbered['ordered_steps'],['F2｜拟结算事实。'])
        self.assertTrue(numbered['player_text'][0].startswith('P2.1 受众 甲'))
        self.assertTrue(numbered['player_text'][1].startswith('P2.2 受众 乙'))

    def test_review_17_profile_and_saved_result_remain_usable_from_current_reviewer(self):
        execution=self.start();h=self.harness([])
        current=h.reviewed_director.reviewer
        old=SemanticReviewer(self.db.work,self.review_model,limits=current.limits,contexts=current.contexts,
            runtime_budget=current.runtime_budget,semantic_view=True,semantic_version=17)
        proposal=h.reviewed_director.director.run(execution).staged_proposal
        context=review_context(self.db.work,execution,proposal)
        result=old.review(execution,context,proposal)
        self.assertEqual(current.review(execution,context,proposal),result)
        self.assertEqual(self.review_model.calls,1)
        self.assertIn('F1｜',self.review_model.requests[0][-1]['content'])
        self.assertNotIn('第 1 版',self.review_model.requests[0][-1]['content'])

    def test_three_candidates_increment_numbers_and_return_the_correct_rejected_labels(self):
        execution=self.start();h=self.harness([self.conditions()])
        self.review_model.replies=[{'content':json.dumps({'verdict':'revise','feedback':f'修改第{i}次提交。'})} for i in (1,2)]
        self.review_model.replies.append({'content':json.dumps({'verdict':'approve','summary':'第三次提交一致。'})})
        for i in (2,3):
            self.director_model.replies.append(call('propose_turn',{
                'settlement':{'facts':f'第{i}次实际抵达乙地。','scene_after':'乙地'},
                'reply':f'第{i}次正文。','evidence':['quote']}))
        self.assertEqual(h.reviewed_director.run(execution).status,'completed')
        for i,messages in enumerate(self.review_model.requests,1):
            self.assertIn(f'F{i}｜',messages[-1]['content'])
            self.assertIn(f'P{i} 受众',messages[-1]['content'])
            self.assertEqual(messages[0]['content'],self.review_model.requests[0][0]['content'])
        second_feedback='\n'.join(m['content'] for m in self.director_model.requests[2]
                                 if m.get('role')=='user' and '独立审阅退回本轮候选' in m['content'])
        self.assertIn('F2｜',second_feedback)
        self.assertIn('P2 受众',second_feedback)
        self.assertEqual((self.director_model.calls,self.review_model.calls,self.condition_model.calls),(3,3,1))

    def test_format_repair_keeps_the_same_candidate_number(self):
        execution=self.start();h=self.harness([self.conditions()])
        self.review_model.replies.insert(0,{'content':'not valid JSON'})
        self.assertEqual(h.reviewed_director.run(execution).status,'completed')
        self.assertEqual(self.review_model.calls,2)
        first,second=self.review_model.requests
        self.assertEqual(first[1]['content'],second[1]['content'])
        self.assertIn('F1｜',second[1]['content'])
        self.assertNotIn('F2｜',json.dumps(second,ensure_ascii=False))

    def test_provider_retry_does_not_advance_the_candidate_number(self):
        execution=self.start();h=self.harness([])
        proposal=h.reviewed_director.director.run(execution).staged_proposal
        context=review_context(self.db.work,execution,proposal)
        self.review_model.replies.insert(0,DirectorModelUnavailable('synthetic unavailable'))
        reviewer=h.reviewed_director.reviewer
        with self.assertRaises(ReviewUnavailable):reviewer.review(execution,context,proposal)
        self.assertEqual(reviewer.review(execution,context,proposal,retry_failed=True).result.verdict,'approve')
        for messages in self.review_model.requests:
            self.assertIn('第 1 版',messages[-1]['content'])
            self.assertIn('F1｜',messages[-1]['content'])
        with self.db.work() as work:
            row=ReviewWork.model_validate(work.states.get(self.f.room,'director',review_work_id(execution.claim.turn_id)).payload)
        self.assertEqual(row.request_count,2)


if __name__=='__main__':unittest.main()
