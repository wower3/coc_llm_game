"""Positive repair control: explicit initial feedback, real repair and real re-review."""

import json
import os
import unittest

from evals.progress_alignment.fixtures import build_case
from evals.progress_alignment.runner import CallBudget,PRIVATE_ROOT,load_registry,write_json
from src_test.config.settings import load_settings
from src_test.service.harness.reviewed_director import ReviewedDirector
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from tests.review_fixtures import review_reply
from tests.test_semantic_review_model_smoke import RecordedCompatibleModel,ReplayThenModel,stage


@unittest.skipUnless(os.getenv("COC_RUN_SEMANTIC_REPAIR_CONTROL")=="1","explicit real repair positive control opt-in required")
class SemanticRepairPositiveControl(unittest.TestCase):
    def test_real_director_repair_and_independent_real_recheck_after_seeded_feedback(self):
        directory=PRIVATE_ROOT/"c004_20261101_repair_control"
        directory.mkdir(parents=True,exist_ok=False)
        budget=CallBudget(12,directory/"reservations.jsonl")
        write_json(directory/"registry.json",{"kind":"positive_repair_control_not_full_natural_run",
            "review_prompt_version":3,"max_external_calls":12,
            "initial_director_replay_reservations":2,"initial_review_feedback_replay_reservations":1,
            "expectation":"real_repair_then_real_review_approve_and_manual_disclosure_inspection",
            "prior_rejected_case_not_replayed_or_overruled":True})
        settings=load_settings()
        case=dict(next(c for c in load_registry()["cases"] if c["id"]=="g06_optional_order_b"))
        case["message"]="现在只向我复述目前已经知道的事情，不移动、不补出他隐瞒的内容，也不向其他人分享。"
        database,execution,_,_=build_case(case)
        bad={"disclosures":[{"text":"你已与守墓人普通交谈，看到口袋的瓶子并察觉他有所隐瞒；除此之外，还没有拿到夜间目击证词。",
            "character_ids":["actor-a"],"source_event_ids":["observed_open","observed_bottle","observed_concealment"]}]}
        director_model=RecordedCompatibleModel(settings.director,"control_director",directory,budget)
        director,_=stage(database,execution,bad,model=director_model)
        seeded=json.loads(review_reply("revise",source="ex_arrival")["content"])
        seeded["summary"]="请保留已有观察，删除以否定句引入的未获线索类别。"
        seeded["issues"][0]["explanation"]="已获信息只支持三条观察；拟披露末句点出了尚未取得的秘密类别。"
        seeded["issues"][0]["revision_hint"]="完整重提，只复述交谈机会、瓶子观察与察觉隐瞒；对其余内容不点名，不加未获线索的否定清单。"
        review_model=RecordedCompatibleModel(settings.review,"control_reviewer",directory,budget)
        reviewer=SemanticReviewer(database.work,ReplayThenModel(review_model,[{"content":json.dumps(seeded,ensure_ascii=False)}]))
        outcome=ReviewedDirector(database.work,director,reviewer).run(execution)
        with database.work() as work:
            events=work.events.list("room-a")
        write_json(directory/"result.json",{"outcome":outcome.model_dump(mode="json"),
            "events":[e.model_dump(mode="json") for e in events],"actual_external_calls":budget.reserved})
        print({"positive_repair_status":outcome.status,"actual_director_calls":len(director_model.calls),
            "actual_review_calls":len(review_model.calls),"actual_external_calls":budget.reserved,
            "synthetic_initial_reservations":3},flush=True)
        self.assertEqual(outcome.status,"completed")
        self.assertGreater(len(director_model.calls),0)
        self.assertGreater(len(review_model.calls),0)
