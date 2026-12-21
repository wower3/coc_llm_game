"""Explicit continuation preserves the turn and grants full independent budgets."""
from src_test.service.harness.versions import CURRENT_DIRECTOR_VERSION
import json
import unittest

from src_test.domain.game.director import DirectorRun
from src_test.domain.game.review import ReviewWork
from src_test.domain.game.runtime_budget import RuntimePolicy, used
from src_test.service.continuation_service import ledger_id
from src_test.service.game_service import GameService
from src_test.service.harness.director_runner import work_id
from src_test.service.harness.semantic_reviewer import review_work_id
from src_test.service.harness.runtime_budget import policy_id
from src_test.service.job_service import JobExecution, JobService, job_id
from tests import test_scene_mode as fixtures
from tests.scene_mode_fixtures import scene_execution, scene_opening
from tests.test_director_actions import call


class ContinuationTests(unittest.TestCase):
    setUp = fixtures.SceneModeOpening.setUp
    def harness(self, condition_replies, **kwargs):
        return fixtures.SceneModeOpening.harness(self, condition_replies, version=CURRENT_DIRECTOR_VERSION, **kwargs)
    conditions = staticmethod(fixtures.SceneModeOpening.conditions)

    def start(self):
        self.f.rooms.assign_character(self.f.owner, self.f.room, self.f.character, self.f.owner.user_id)
        self.f.player = self.f.owner
        self.f.spec = scene_opening(self.f)
        self.f.prepare()
        self.assertEqual(self.f.initialize().status_code, 200)
        return scene_execution(self.f)

    def saved(self, key, model):
        with self.db.work() as work:
            return model.model_validate(work.states.get(self.f.room, 'director', key).payload)

    def view(self, turn):
        return GameService(self.db.work).get(self.f.owner, self.f.room, turn)

    def resume(self, view):
        body = {'kind': view.continuation.kind, 'expected_revision': view.revision,
                'expected_job_revision': view.continuation.job_revision}
        response = self.f.client.post(self.f.path+'/turns/'+view.turn_id+'/continue',
                                      headers=self.f.owner_headers, json=body)
        self.assertEqual(response.status_code, 202, response.text)
        jobs = JobService(self.db.work)
        claim = jobs.claim(self.f.room, job_id(self.f.room, view.turn_id, body['kind']),
                           worker_id='continued-test', ttl_seconds=900, expected_turn_revision=view.revision)
        return JobExecution(jobs, claim), body

    def test_historical_profile_has_no_offer_and_cannot_allocate_a_segment(self):
        from copy import deepcopy
        from src_test.domain.game.director import DirectorModelUnavailable
        execution = self.start()
        h = self.harness([])
        self.director_model.replies.insert(0, DirectorModelUnavailable('offline'))
        h.director(execution, None)
        turn = execution.claim.turn_id
        paused = self.view(turn)
        body = {'kind': 'director', 'expected_revision': paused.revision,
                'expected_job_revision': paused.continuation.job_revision}
        with self.db.work() as work:
            key = work_id(turn)
            row = work.states.get(self.f.room, 'director', key)
            payload = deepcopy(row.payload)
            payload['profile']['prompt_hash'] = 'historical-input-identity'
            work.states.put(self.f.room, 'director', key, payload, expected_version=row.version)
            work.commit()
        before = deepcopy(self.db.data)
        self.assertIsNone(self.view(turn).continuation)
        response = self.f.client.post(self.f.path+'/turns/'+turn+'/continue',
            headers=self.f.owner_headers, json=body)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.db.data, before)
        self.assertEqual(self.director_model.calls, 1)

    def test_revision_limit_resumes_same_candidate_numbers_and_can_grant_again(self):
        execution = self.start(); turn = execution.claim.turn_id
        h = self.harness([self.conditions()])
        maximum = h.reviewed_director.reviewer.limits.max_semantic_revisions
        self.review_model.replies = [{'content': json.dumps({'verdict':'revise','feedback':'补齐实际事实。'})}
                                     for _ in range(maximum*3+4)]
        self.director_model.replies += [call('propose_turn', {
            'settlement':{'facts':f'实际第{i}版抵达乙地。','scene_after':'乙地'},
            'reply':f'你实际抵达乙地，第{i}版。','evidence':['quote']})
            for i in range(2, maximum*3+5)]
        h.director(execution, None)
        paused = self.view(turn)
        self.assertIsNotNone(paused.continuation)
        self.assertEqual(self.db.data['sessions'][self.f.room].state_version, 1)
        before = self.saved(review_work_id(turn), ReviewWork)
        self.assertEqual(len(before.applied_feedback_ids), maximum)
        original = self.saved(policy_id(turn), RuntimePolicy)
        self.db.clock = lambda: original.expires_at + 86400
        execution, body = self.resume(paused)
        granted = self.saved(review_work_id(turn), ReviewWork)
        self.assertEqual(granted.reserved_calls, before.reserved_calls)
        self.assertEqual(granted.results, before.results)
        self.assertEqual(granted.profile, before.profile)
        self.assertEqual(used(granted, 'semantic_revisions', len(granted.applied_feedback_ids)), 0)
        policy = self.saved(policy_id(turn), RuntimePolicy)
        self.assertEqual(policy.expires_at-policy.segment.started_at, original.limits.max_elapsed_seconds)
        self.assertEqual(policy.started_at, original.started_at)
        # The same HTTP request after the worker claims it cannot issue another grant.
        duplicate = self.f.client.post(self.f.path+'/turns/'+turn+'/continue', headers=self.f.owner_headers, json=body)
        self.assertEqual(duplicate.status_code, 202, duplicate.text)
        h.director(execution, None)
        second = self.saved(review_work_id(turn), ReviewWork)
        self.assertEqual(len(second.applied_feedback_ids), maximum*2)
        self.assertEqual(used(second, 'semantic_revisions', len(second.applied_feedback_ids)), maximum)
        execution, _ = self.resume(self.view(turn))
        self.review_model.replies = [{'content': json.dumps({'verdict':'approve','summary':'本版一致。'})}]
        h.director(execution, None)
        self.assertEqual(self.view(turn).status, 'completed')
        self.assertEqual(self.db.data['sessions'][self.f.room].state_version, 2)
        with self.db.work() as work:
            ledger = work.states.get(self.f.room, 'director', ledger_id(turn)).payload
            self.assertEqual(len(ledger['segments']), 2)
        last_input = self.review_model.requests[-1][-2]['content']
        self.assertIn(f'F{maximum*2+1}｜', last_input)
        # Lost response repeated even after settlement stays idempotent.
        response = self.f.client.post(self.f.path+'/turns/'+turn+'/continue', headers=self.f.owner_headers, json=body)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.db.data['sessions'][self.f.room].state_version, 2)

    def test_owner_authority_stale_request_and_double_click(self):
        execution = self.start(); h = self.harness([])
        JobService(self.db.work).stop(execution.claim)
        view = self.view(execution.claim.turn_id)
        body = {'kind':'director','expected_revision':view.revision,
                'expected_job_revision':view.continuation.job_revision}
        path = self.f.path+'/turns/'+view.turn_id+'/continue'
        self.assertEqual(self.f.client.post(path, headers=self.f.player_headers, json=body).status_code, 403)
        self.assertEqual(self.f.client.post(path, headers=self.f.owner_headers,
                                          json={**body,'expected_revision':view.revision+1}).status_code, 409)
        self.assertEqual(self.f.client.post(path, headers=self.f.owner_headers, json=body).status_code, 202)
        self.assertEqual(self.f.client.post(path, headers=self.f.owner_headers, json=body).status_code, 202)
        with self.db.work() as work:
            self.assertEqual(len(work.states.get(self.f.room,'director',ledger_id(view.turn_id)).payload['segments']), 1)
        self.assertEqual(self.director_model.calls, 0)

    def test_model_failure_retries_saved_director_work_without_reset(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        execution = self.start(); h = self.harness([self.conditions()])
        self.director_model.replies.insert(0, DirectorModelUnavailable('offline interruption'))
        result = h.reviewed_director.run(execution)
        self.assertNotEqual(result.status, 'completed')
        JobService(self.db.work).stop(execution.claim)
        turn = execution.claim.turn_id
        before = self.saved(work_id(turn), DirectorRun)
        execution, _ = self.resume(self.view(turn))
        h.director(execution, None)
        after = self.saved(work_id(turn), DirectorRun)
        self.assertEqual(self.view(turn).status, 'completed')
        self.assertEqual(after.profile, before.profile)
        self.assertEqual(after.reserved_calls, before.reserved_calls+1)
        self.assertEqual(after.budget_start.reserved_calls, before.reserved_calls)
        self.assertEqual(self.director_model.calls, 2)

    def test_condition_failure_gets_full_three_calls_and_retains_prior_approval(self):
        from src_test.domain.game.director import DirectorModelUnavailable
        from src_test.service.harness.scene_condition_agent import ConditionWork, work_id as condition_id
        execution = self.start(); turn = execution.claim.turn_id
        h = self.harness([DirectorModelUnavailable('offline') for _ in range(3)])
        # Automatic retries spend the original condition role limit.
        for _ in range(3):
            self.assertNotEqual(h.reviewed_director.run(execution).status, 'completed')
        before = self.saved(condition_id(turn), ConditionWork)
        self.assertEqual(before.reserved_calls, 3)
        JobService(self.db.work).stop(execution.claim)
        execution, _ = self.resume(self.view(turn))
        self.condition_model.replies = [DirectorModelUnavailable('offline'), DirectorModelUnavailable('offline'), self.conditions()]
        for _ in range(2):
            self.assertNotEqual(h.reviewed_director.run(execution, retry_failed=True).status, 'completed')
        self.assertEqual(h.reviewed_director.run(execution, retry_failed=True).status, 'completed')
        after = self.saved(condition_id(turn), ConditionWork)
        self.assertEqual((after.reserved_calls, used(after,'reserved_calls')), (6,3))
        self.assertEqual(self.director_model.calls, 1)
        self.assertEqual(self.db.data['sessions'][self.f.room].state_version, 2)

    def test_review_format_exhaustion_retries_with_fresh_request_but_same_candidate(self):
        execution = self.start(); h = self.harness([self.conditions()])
        maximum = h.reviewed_director.reviewer.limits.max_format_revisions
        self.review_model.replies = [{'content':'invalid JSON'} for _ in range(maximum+1)]
        h.director(execution, None)
        turn = execution.claim.turn_id
        before = self.saved(review_work_id(turn), ReviewWork)
        self.assertEqual(before.status, 'exhausted')
        self.review_model.replies = [{'content':json.dumps({'verdict':'approve','summary':'候选一致。'})}]
        execution, _ = self.resume(self.view(turn))
        h.director(execution, None)
        after = self.saved(review_work_id(turn), ReviewWork)
        self.assertEqual(self.view(turn).status, 'completed')
        self.assertEqual(after.reserved_calls, before.reserved_calls+1)
        self.assertEqual(after.format_revisions, 0)
        self.assertEqual(self.director_model.calls, 1)
        self.assertIn('F1｜', self.review_model.requests[-1][-2]['content'])

    def test_role_limits_count_delta_and_reject_excess_or_counter_rollback(self):
        from pydantic import ValidationError
        from src_test.domain.game.director import DirectorModelUnavailable
        execution = self.start(); h = self.harness([])
        self.director_model.replies.insert(0, DirectorModelUnavailable('offline'))
        h.director(execution, None)
        turn = execution.claim.turn_id
        self.resume(self.view(turn))
        record = self.saved(work_id(turn), DirectorRun)
        for field, cap in [('reserved_calls',record.profile.limits.max_model_calls),
                           ('tool_calls',record.profile.limits.max_tool_calls),
                           ('revisions',record.profile.limits.max_revisions),
                           ('total_input_chars',record.profile.limits.max_total_input_chars)]:
            with self.subTest(field=field):
                base = getattr(record.budget_start, field)
                full = {**record.model_dump(), field:base+cap}
                self.assertEqual(used(DirectorRun.model_validate(full),field),cap)
                with self.assertRaises(ValidationError):DirectorRun.model_validate({**full,field:base+cap+1})
        with self.assertRaises(ValidationError):
            DirectorRun.model_validate({**record.model_dump(),'reserved_calls':0})

    def test_saved_dice_survives_continuation_and_applies_once(self):
        from src_test.domain.game.checks import CheckRequest
        from src_test.service.check_service import CheckService
        from tests.check_fixtures import SequenceRandom
        execution = self.start(); turn = execution.claim.turn_id
        rng = SequenceRandom(3)
        with self.db.work() as work:
            revision = work.turns.get(self.f.room, turn).revision
        check = CheckService(self.db.work, random_below=rng).resolve(self.f.room, turn,
            execution_id=execution.claim.lease_id, expected_revision=revision,
            request=CheckRequest(action_id='saved-die',plan={'kind':'dice','expression':'1d6'}))
        JobService(self.db.work).stop(execution.claim)
        h = self.harness([self.conditions()])
        execution, _ = self.resume(self.view(turn)); h.director(execution, None)
        with self.db.work() as work:
            saved = work.checks.for_turn(self.f.room, turn)
        self.assertEqual(len(saved), 1)
        self.assertEqual((saved[0].check_id, saved[0].request, saved[0].outcome), (check.check_id,check.request,check.outcome))
        self.assertEqual(saved[0].applied_state_version, 2)
        self.assertEqual(rng.calls, 1)

    def test_narration_and_publication_resume_without_director_or_world_repetition(self):
        from src_test.domain.game.feed import FeedAcknowledgement
        from src_test.service.feed_service import FeedService
        execution = self.start(); turn = execution.claim.turn_id
        h = self.harness([self.conditions()]); h.director(execution, None)
        jobs = JobService(self.db.work)
        claim = jobs.claim(self.f.room, job_id(self.f.room,turn,'narration'),worker_id='interrupted-output',ttl_seconds=900)
        h.narrator._start(JobExecution(jobs,claim))
        jobs.stop(claim)
        events = dict(self.db.data['events'])
        resumed, _ = self.resume(self.view(turn)); h.narration(resumed, None)
        self.assertEqual(self.db.data['events'],events)
        self.assertEqual(len(self.db.data['outbox']), 1)
        claim = jobs.claim(self.f.room, job_id(self.f.room,turn,'publication'),worker_id='interrupted-delivery',ttl_seconds=900)
        jobs.stop(claim)
        paused = self.view(turn)
        self.assertEqual(paused.continuation.kind, 'publication')
        response = self.f.client.post(self.f.path+'/turns/'+turn+'/continue',headers=self.f.owner_headers,
            json={'kind':'publication','expected_revision':paused.revision,'expected_job_revision':paused.continuation.job_revision})
        self.assertEqual(response.status_code,202,response.text)
        feed = FeedService(self.db.work); page = feed.page(self.f.owner,self.f.room)
        self.assertEqual(len(page.items),1)
        feed.acknowledge(self.f.owner,self.f.room,page.items[0].message_id,FeedAcknowledgement(receipt_token=page.items[0].receipt_token))
        self.assertEqual(self.view(turn).processing.publication,'succeeded')
        self.assertEqual(self.director_model.calls,1)
        self.assertEqual(self.db.data['events'],events)
        self.assertEqual(len(self.db.data['outbox']),1)


if __name__ == '__main__': unittest.main()
