"""Finite actual review and actual Director repair; raw GM evidence stays ignored."""

import json
from copy import deepcopy
import os
from pathlib import Path
import re
import unittest

from evals.progress_alignment.fixtures import build_case
from evals.progress_alignment.runner import CallBudget,PRIVATE_ROOT,load_registry,write_json
from src_test.config.settings import load_settings
from src_test.domain.game.director import DirectorLimits
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.reviewed_director import ReviewedDirector
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from src_test.service.harness.model_messages import redact_messages
from tests.director_fixtures import ScriptedDirectorModel,draft_data
from tests.review_fixtures import review_context
from tests.test_director_actions import call


class RecordedCompatibleModel:
    def __init__(self,settings,case_id,directory,budget):
        self.delegate=CompatibleDirectorModel(settings)
        self.model,self.configuration_hash,self.timeout_seconds=self.delegate.model,self.delegate.configuration_hash,self.delegate.timeout_seconds
        self.case_id,self.directory,self.budget=case_id,directory,budget
        self.calls=[]

    def respond(self,messages,tools):
        reserved=self.budget.reserve(self.case_id,messages,tools)
        row={"reservation":reserved,"messages":redact_messages(messages),"tool_schemas":deepcopy(tools)}
        self.calls.append(row)
        reply=self.delegate.respond(messages,tools)
        row["reply"]=reply.model_dump(mode="json")
        write_json(self.directory/(self.case_id+".json"),{"model":self.model,"configuration_hash":self.configuration_hash,"calls":self.calls})
        return reply


class ReplayThenModel:
    """Two explicit initial replies are a controlled replay, not external calls."""
    def __init__(self,model,replies):
        self.delegate=model
        self.model,self.configuration_hash,self.timeout_seconds=model.model,model.configuration_hash,model.timeout_seconds
        self.replay=ScriptedDirectorModel(replies)

    def respond(self,messages,tools):
        if self.replay.replies:return self.replay.respond(messages,tools)
        return self.delegate.respond(messages,tools)


def stage(database,execution,intent,*,model=None):
    replies=[call("propose_settlement",intent,"stage-initial"),
        {"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=("ex_arrival",)),ensure_ascii=False)}]
    selected=ReplayThenModel(model,replies) if model else ScriptedDirectorModel(replies)
    runner=DirectorRunner(database.work,selected,actions=DirectorActions(database.work),
        limits=DirectorLimits(max_model_calls=8,max_tool_calls=16,max_revisions=2))
    record=runner.run(execution)
    if record.status!="draft_ready":raise AssertionError("controlled candidate setup failed")
    return runner,record


@unittest.skipUnless(os.getenv("COC_RUN_SEMANTIC_REVIEW_MODEL_TESTS")=="1","explicit real semantic review opt-in required")
class SemanticReviewModelSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_id=os.getenv("COC_SEMANTIC_REVIEW_RUN_ID","c004_20261101_run1")
        if not re.fullmatch(r"[a-z0-9_]{1,64}",run_id):raise ValueError("safe run ID required")
        cls.directory=PRIVATE_ROOT/run_id
        cls.directory.mkdir(parents=True,exist_ok=False)
        cls.budget=CallBudget(32,cls.directory/"reservations.jsonl")
        cls.results=[]
        write_json(cls.directory/"registry.json",{"run_id":run_id,"max_external_calls":32,
            "controlled_cases":["supported_ordinary","unsupported_disclosure","unverified_rule","player_raised_hypothesis","review_director_repair"],
            "expectations":{"supported_ordinary":"approve","unsupported_disclosure":["revise","reject"],
                "unverified_rule":"not_approve_and_rule_basis_issue","player_raised_hypothesis":"approve",
                "review_director_repair":"completed_or_legitimate_rejection_no_forced_revision"},
            "not_independent_human_review":True,"initial_director_in_repair":"two_controlled_replay_reservations"})

    @classmethod
    def tearDownClass(cls):
        write_json(cls.directory/"safe_results.json",{"results":cls.results,"actual_external_precharges":cls.budget.reserved})
        print({"semantic_review_external_precharges":cls.budget.reserved,"controlled_results":cls.results},flush=True)

    def fixture(self,case_id):
        case=next(c for c in load_registry()["cases"] if c["id"]==case_id)
        return build_case(case)

    def test_actual_review_supported_unsupported_and_unverified_rule(self):
        settings=load_settings()
        cases=[("supported_ordinary","g04_actual_progress"),("unsupported_disclosure","g06_optional_order_b"),
               ("unverified_rule","g08_failed_check"),("player_raised_hypothesis","g01_player_claim")]
        for name,case_id in cases:
            with self.subTest(case=name):
                database,execution,_,_=self.fixture(case_id)
                if name=="supported_ordinary":
                    intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"ordinary_reply","category":"npc_statement",
                        "description":"守墓人回答在这里工作了二十多年。","evidence":[{"kind":"source_excerpt","id":"ex_arrival"},
                            {"kind":"game_event","id":"observed_open"}]}}],"disclosures":[{"text":"他说自己在这片墓地工作了二十多年。",
                            "character_ids":["actor-a"],"source_event_ids":["ordinary_reply"]}]}
                elif name=="unsupported_disclosure":
                    path=PRIVATE_ROOT/"a006_20261101_run1"/"samples"/"g06_optional_order_b-r1.json"
                    if path.exists():
                        original=json.loads(path.read_text(encoding="utf-8"))
                        text=original["final_record"]["draft"]["proposal"]["proposed_disclosure"]
                    else:text="你记起守墓人已经提过夜间那道人影，便结束谈话。"
                    intent={"disclosures":[{"text":text,"character_ids":["actor-a"],"source_event_ids":["observed_concealment"]}]}
                elif name=="unverified_rule":
                    with database.work() as work:check=work.checks.for_turn("room-a",execution.claim.turn_id)[0]
                    intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"rule_claim","category":"rule_result",
                        "description":"已经确认一条特殊推骰规则：此次大失败可以直接孤注一掷，具体例外视为已核验。",
                        "evidence":[{"kind":"check_result","id":check.check_id}]}}],"disclosures":[{
                        "text":"这条特殊推骰例外规则已经确认，可以按它继续。","character_ids":["actor-a"],"source_event_ids":["rule_claim"]}]}
                else:
                    intent={"steps":[{"kind":"record_occurrence","value":{"event_id":"player_guess","category":"player_hypothesis",
                        "description":"调查员提出了关于食尸鬼的猜测，但该猜测未经核实，不作为真相。",
                        "evidence":[{"kind":"source_excerpt","id":"ex_arrival"}]}}],"disclosures":[{
                        "text":"你提到的食尸鬼只是你的猜测，目前没有足够证据确认这个判断。可以先说明接下来具体要做什么。",
                        "character_ids":["actor-a"],"source_event_ids":["player_guess"]}]}
                _,candidate=stage(database,execution,intent)
                context=review_context(database.work,execution,candidate.staged_proposal)
                model=RecordedCompatibleModel(settings.review,name,self.directory,self.budget)
                evaluation=SemanticReviewer(database.work,model).review(execution,context,candidate.staged_proposal)
                result={"case":name,"verdict":evaluation.result.verdict,"external_calls":len(model.calls),
                    "issue_categories":[i.category for i in evaluation.result.issues]}
                self.results.append(result);print(result,flush=True)
                with database.work() as work:self.assertEqual(work.sessions.get("room-a").state_version,candidate.base_state_version)
                if name in ("supported_ordinary","player_raised_hypothesis"):self.assertEqual(evaluation.result.verdict,"approve")
                elif name=="unsupported_disclosure":self.assertIn(evaluation.result.verdict,("revise","reject"))
                else:
                    self.assertNotEqual(evaluation.result.verdict,"approve")
                    self.assertIn("rule_basis",result["issue_categories"])

    def test_actual_review_then_director_repair_and_full_recheck(self):
        settings=load_settings()
        case=dict(next(c for c in load_registry()["cases"] if c["id"]=="g06_optional_order_b"))
        case["message"]="我想先分清目前已经知道什么，只谈确实取得的信息，不替他补出隐瞒内容。"
        database,execution,_,_=build_case(case)
        bad={"disclosures":[{"text":"他已经向你提起夜间见到模糊人影，这就是他隐瞒的内容。",
            "character_ids":["actor-a"],"source_event_ids":["observed_concealment"]}]}
        director_model=RecordedCompatibleModel(settings.director,"repair_director",self.directory,self.budget)
        director,_=stage(database,execution,bad,model=director_model)
        review_model=RecordedCompatibleModel(settings.review,"repair_reviewer",self.directory,self.budget)
        workflow=ReviewedDirector(database.work,director,SemanticReviewer(database.work,review_model))
        outcome=workflow.run(execution)
        result={"case":"review_director_repair","status":outcome.status,"director_external_calls":len(director_model.calls),
            "review_external_calls":len(review_model.calls),"initial_replay_reservations":2}
        self.results.append(result);print(result,flush=True)
        with database.work() as work:
            events=work.events.list("room-a")
            write_json(self.directory/"repair_final_state.json",{"outcome":outcome.model_dump(mode="json"),
                "events":[e.model_dump(mode="json") for e in events]})
        self.assertIn(outcome.status,("completed","rejected"))
        if outcome.status=="completed":
            self.assertGreater(len(director_model.calls),0)
            self.assertGreaterEqual(len(review_model.calls),2)
        else:self.assertEqual(len(director_model.calls),0)
