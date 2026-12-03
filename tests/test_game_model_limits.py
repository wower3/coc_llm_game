"""Role limits reach the real adapter without changing shared turn policies."""
from dataclasses import replace
from pathlib import Path
import unittest

import httpx

from scripts.playtest import configure_playtest_models
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings


class GameModelLimitTests(unittest.TestCase):
    def settings(self, **overrides):
        return load_settings(Path('unused-game-model-limits.env'), environ={
            'COC_DIRECTOR_MODEL':'test-only', 'COC_DIRECTOR_API_KEY':'test-key',
            'COC_DIRECTOR_BASE_URL':'https://model.invalid', **overrides})

    def test_review_headroom_reaches_both_compositions_and_real_request(self):
        base = self.settings()
        for relaxed, multiplier, director_tokens, turn_calls in ((False,1,8192,24),(True,2,16384,120)):
            with self.subTest(relaxed=relaxed):
                settings = configure_playtest_models(base, thinking_mode='provider_default', relaxed_budget=relaxed)
                harness = assemble_harness(lambda:None, settings, director_semantic_version=35,
                    budget_multiplier=multiplier, relaxed_execution_budget=relaxed)
                director = harness.reviewed_director.director
                reviewer = harness.reviewed_director.reviewer
                conditions = harness.reviewed_director.condition_agent
                self.assertEqual((director.model.max_output_tokens, reviewer.model.max_output_tokens,
                    conditions.model.max_output_tokens), (director_tokens,32768,director_tokens))
                self.assertEqual(director.runtime_budget.limits.max_model_calls,turn_calls)
                sent=[]
                def respond(request):
                    import json
                    sent.append(json.loads(request.content))
                    return httpx.Response(200,json={'choices':[{'message':{'content':'{"verdict":"approve","summary":"ok"}'},
                        'finish_reason':'stop'}]})
                with httpx.Client(transport=httpx.MockTransport(respond)) as client:
                    reviewer.model._client=client
                    reviewer.model.respond([{'role':'user','content':'test'}],())
                self.assertEqual(sent[0]['max_tokens'],32768)
                self.assertNotIn('thinking',sent[0])
                self.assertEqual(base.director.max_output_tokens,8192)

    def test_explicit_role_override_and_existing_profile_stay_distinct(self):
        base=self.settings(COC_REVIEW_MAX_OUTPUT_TOKENS='12000',COC_DIRECTOR_MAX_OUTPUT_TOKENS='4096')
        ordinary=configure_playtest_models(base,thinking_mode='provider_default',relaxed_budget=False)
        relaxed=configure_playtest_models(base,thinking_mode='provider_default',relaxed_budget=True)
        self.assertEqual((ordinary.director.max_output_tokens,ordinary.review.max_output_tokens),(4096,12000))
        self.assertEqual((relaxed.director.max_output_tokens,relaxed.review.max_output_tokens),(16384,16384))
        current=self.settings()
        old=replace(current,review=replace(current.review,max_output_tokens=8192))
        new_harness=assemble_harness(lambda:None,current,director_semantic_version=35)
        old_harness=assemble_harness(lambda:None,old,director_semantic_version=35)
        self.assertEqual(new_harness.reviewed_director.director.profile,old_harness.reviewed_director.director.profile)
        self.assertNotEqual(new_harness.reviewed_director.reviewer.profile,old_harness.reviewed_director.reviewer.profile)
        self.assertEqual(new_harness.reviewed_director.reviewer.limits,old_harness.reviewed_director.reviewer.limits)
