"""A new review policy must preserve the original saved review lifecycle."""
import json
import unittest

from src_test.domain.game.director import DirectorModelUnavailable
from src_test.domain.game.review import ReviewConflict, ReviewUnavailable, ReviewWork
from src_test.service.harness.semantic_reviewer import SemanticReviewer, review_work_id
from tests.review_fixtures import review_context
from tests.scene_mode_fixtures import scene_execution
from tests.test_director_actions import call
from tests import test_scene_mode as fixtures


class ReviewFreePlayTests(unittest.TestCase):
    setUp = fixtures.SceneModeOpening.setUp
    harness = fixtures.SceneModeOpening.harness
    conditions = staticmethod(fixtures.SceneModeOpening.conditions)

    def start(self):
        self.f.prepare()
        self.assertEqual(self.f.initialize().status_code, 200)
        return scene_execution(self.f)

    def previous_reviewer(self, current):
        old = SemanticReviewer(self.db.work, self.review_model, limits=current.limits,
            contexts=current.contexts, runtime_budget=current.runtime_budget,
            semantic_view=True, semantic_version=19)
        self.assertEqual(current.pre_free_play_profile, old.profile)
        self.assertNotEqual(current.profile, old.profile)
        for field in ('configuration_hash', 'tools_hash', 'schema_hash', 'rule_profile_hash', 'limits'):
            self.assertEqual(getattr(current.profile, field), getattr(old.profile, field))
        return old

    def saved_review(self, execution):
        with self.db.work() as work:
            return ReviewWork.model_validate(work.states.get(
                self.f.room, 'director', review_work_id(execution.claim.turn_id)).payload)

    def test_failed_review_19_resumes_original_prompt_and_keeps_reserved_calls(self):
        execution = self.start(); h = self.harness([])
        current = h.reviewed_director.reviewer; old = self.previous_reviewer(current)
        proposal = h.reviewed_director.director.run(execution).staged_proposal
        context = review_context(self.db.work, execution, proposal)
        self.review_model.replies.insert(0, DirectorModelUnavailable('synthetic interruption'))
        with self.assertRaises(ReviewUnavailable):
            old.review(execution, context, proposal)
        self.assertEqual(self.saved_review(execution).reserved_calls, 1)
        self.assertEqual(current.review(execution, context, proposal, retry_failed=True).result.verdict, 'approve')
        self.assertEqual(self.review_model.calls, 2)
        self.assertEqual(self.review_model.requests[0][0], self.review_model.requests[1][0])
        saved = self.saved_review(execution)
        self.assertEqual((saved.profile, saved.reserved_calls, saved.request_count), (old.profile, 2, 2))

    def test_cached_review_19_is_reused_without_new_model_calls(self):
        execution = self.start(); h = self.harness([])
        current = h.reviewed_director.reviewer; old = self.previous_reviewer(current)
        proposal = h.reviewed_director.director.run(execution).staged_proposal
        context = review_context(self.db.work, execution, proposal)
        approved = old.review(execution, context, proposal)
        self.assertEqual(current.review(execution, context, proposal), approved)
        self.assertEqual(self.review_model.calls, 1)
        self.assertEqual(self.saved_review(execution).profile, old.profile)

    def test_old_19_revision_keeps_f2_labels_and_original_prompt_through_commit(self):
        execution = self.start(); h = self.harness([self.conditions()])
        current = h.reviewed_director.reviewer; old = self.previous_reviewer(current)
        self.review_model.replies = [
            {'content': json.dumps({'verdict': 'revise', 'feedback': '修订后重新提交。'})},
            {'content': json.dumps({'verdict': 'approve', 'summary': '修订一致。'})}]
        self.director_model.replies.append(call('propose_turn', {
            'settlement': {'facts': '修订后实际抵达乙地。', 'scene_after': '乙地'},
            'reply': '你抵达乙地。', 'evidence': ['quote']}))
        proposal = h.reviewed_director.director.run(execution).staged_proposal
        context = review_context(self.db.work, execution, proposal)
        self.assertEqual(old.review(execution, context, proposal).result.verdict, 'revise')
        self.assertEqual(current.candidate_label_mode(old.profile), 'numbered')
        self.assertEqual(h.reviewed_director.run(execution).status, 'completed')
        self.assertEqual(self.review_model.calls, 2)
        first, second = self.review_model.requests
        self.assertEqual(first[0], second[0])
        self.assertIn('F2｜修订后实际抵达乙地。', second[-1]['content'])
        saved = self.saved_review(execution)
        self.assertEqual((saved.profile, saved.reserved_calls), (old.profile, 2))
        self.assertEqual(len(saved.applied_feedback_ids), 1)

    def test_unknown_review_profile_cannot_reset_work_or_get_new_policy(self):
        execution = self.start(); h = self.harness([])
        current = h.reviewed_director.reviewer; old = self.previous_reviewer(current)
        proposal = h.reviewed_director.director.run(execution).staged_proposal
        context = review_context(self.db.work, execution, proposal)
        old.review(execution, context, proposal)
        key = review_work_id(execution.claim.turn_id)
        with self.db.work() as work:
            row = work.states.get(self.f.room, 'director', key)
            payload = {**row.payload, 'profile': {**row.payload['profile'], 'prompt_hash': 'f' * 64}}
            work.states.put(self.f.room, 'director', key, payload, expected_version=row.version); work.commit()
        with self.assertRaises(ReviewConflict):
            current.review(execution, context, proposal)
        self.assertEqual(self.review_model.calls, 1)
        self.assertEqual(self.saved_review(execution).reserved_calls, 1)


if __name__ == '__main__':
    unittest.main()
