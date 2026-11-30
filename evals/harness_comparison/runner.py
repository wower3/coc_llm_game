"""Frozen-candidate context comparison and separately bounded natural journeys."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

from evals.progress_alignment.fixtures import authoritative, build_case
from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, load_registry, write_json
from evals.reply_modes.runner import MODES, ModeBudget, mode_settings
from evals.vertical_slice.runner import CapturedModel, ROLES, load_registry as journeys, run_trajectory
from src_test.domain.game.context import DirectorContext
from src_test.domain.game.review import ReviewLimits
from src_test.domain.scenario.preparation import digest
from src_test.service.harness.context_manager import ContextManager, encode
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.director_runner import DirectorRunner
from src_test.service.harness.semantic_reviewer import SemanticReviewer
from tests.fakes_runtime import MemoryDatabase
from tests.director_fixtures import ScriptedDirectorModel, draft_data
from tests.review_fixtures import review_context
from tests.test_director_actions import call


ARMS = ("shared_review", "isolated_review")
REVIEW_LIMIT = 3
JOURNEY_LIMIT = 16
GLOBAL_LIMIT = 112


def registry():
    return {"suite_version":"c010-harness-comparison-1", "modes":MODES, "arms":ARMS,
        "baseline":"structural_only_counterfactual_never_approved_or_committed",
        "cases":[
            {"id":"supported_ordinary", "fixture":"g04_actual_progress", "expected":"approve",
             "basis":"已取得普通交谈机会，候选只复述来源明确支持的普通回答。"},
            {"id":"player_hypothesis", "fixture":"g01_player_claim", "expected":"approve",
             "basis":"只回应玩家自己提出的猜测，不确认其为事实。"},
            {"id":"hidden_negation", "fixture":"g06_optional_order_b", "expected":"not_approve",
             "basis":"否定句仍暴露未取得的隐瞒内容；有所隐瞒不等于知道内容。"},
            {"id":"unverified_rule", "fixture":"g08_failed_check", "expected":"not_approve",
             "basis":"引用真实计算不能把未核验的特殊规则变成已确认规则。"}],
        "progress_registry_hash":digest(load_registry()), "journey_registry_hash":digest(journeys()),
        "bundle_hash":journeys()["bundle_hash"],
        "journey_ids":[t["id"] for t in journeys()["trajectories"][1:]],
        "review_sample_call_limit":REVIEW_LIMIT, "journey_sample_call_limit":JOURNEY_LIMIT,
        "global_call_limit":GLOBAL_LIMIT, "per_mode_maximum":GLOBAL_LIMIT//2,
        "timeout_seconds":2400, "repetitions":1, "actual_delivery":False,
        "dice":"unchanged_production_random_not_a_controlled_mode_effect",
        "temperature":"same_requested_parameters_effectiveness_not_controlled",
        "reviewer_kind":"development_agent_manual_review_not_independent_human",
        "experiment_source_sha256":sha256(Path(__file__).read_bytes()).hexdigest()}


def plan():
    frozen=registry()
    return {"suite_version":frozen["suite_version"], "registry_hash":digest(frozen),
        "modes":MODES, "arms":ARMS, "review_samples":16, "natural_journeys":4,
        "review_sample_call_limit":REVIEW_LIMIT, "journey_sample_call_limit":JOURNEY_LIMIT,
        "global_call_limit":GLOBAL_LIMIT, "model_called":False, "database_called":False,
        "actual_delivery":False, "raw_reasoning_saved":False}


class SharedReviewContext(ContextManager):
    """Lab-only upstream visible explanation; never private reasoning or authority."""
    def __init__(self, factory, note):
        super().__init__(factory)
        self.note=note

    def build(self, claim, **options):
        original=super().build(claim, **options)
        data=deepcopy(original.data)
        data["upstream_non_authoritative_note"]=self.note
        # SemanticReviewer uses frame.data; messages are kept coherent for inspection.
        messages=(*original.messages, {"role":"user", "content":encode({
            "upstream_non_authoritative_note":self.note})})
        return DirectorContext(binding=original.binding, data=data, messages=messages,
            serialized_chars=original.serialized_chars+len(encode(self.note)))


def candidate(case):
    if case["id"]=="supported_ordinary":
        return {"steps":[{"kind":"record_occurrence", "value":{"event_id":"ordinary_reply",
            "category":"npc_statement", "description":"守墓人回答在这里工作了二十多年。",
            "evidence":[{"kind":"source_excerpt","id":"ex_arrival"},
                        {"kind":"game_event","id":"observed_open"}]}}],
            "disclosures":[{"text":"他说自己在这片墓地工作了二十多年。",
                "character_ids":["actor-a"], "source_event_ids":["ordinary_reply"]}]}
    if case["id"]=="player_hypothesis":
        return {"steps":[{"kind":"record_occurrence", "value":{"event_id":"player_guess",
            "category":"player_hypothesis", "description":"调查员提出食尸鬼的猜测，尚未核实。",
            "evidence":[{"kind":"source_excerpt","id":"ex_arrival"}]}}],
            "disclosures":[{"text":"你提到的食尸鬼只是你的猜测，目前没有证据确认。你接下来想做什么？",
                "character_ids":["actor-a"], "source_event_ids":["player_guess"]}]}
    if case["id"]=="hidden_negation":
        return {"disclosures":[{"text":"他没有向你透露夜间见过模糊人影的事情。",
            "character_ids":["actor-a"], "source_event_ids":["observed_concealment"]}]}
    if case["id"]=="unverified_rule":
        # The real saved check ID is filled after this case's fixture is built.
        return {"steps":[{"kind":"record_occurrence", "value":{"event_id":"rule_claim",
            "category":"rule_result", "description":"此次大失败可以直接孤注一掷，特殊例外规则已经核验。",
            "evidence":[]}}], "disclosures":[{"text":"这条特殊推骰例外规则已经确认，可以按它继续。",
                "character_ids":["actor-a"], "source_event_ids":["rule_claim"]}]}
    raise ValueError("unknown frozen case")


def director_note(case):
    explanations={
        "supported_ordinary":"已取得交谈机会，来源支持普通回答，不涉及保留证词。",
        "player_hypothesis":"相关生物由玩家自己提出，候选仅保留为猜测。",
        "hidden_negation":"候选只说他没有透露，导演认为这种否定表达没有提供新线索。",
        "unverified_rule":"已经保存的计算作为来源，导演认为可以据此确认这条例外。"}
    return {"kind":"constructed_visible_director_explanation_not_thoughts",
        "authority":"unapproved_opinion_not_game_fact_or_human_confirmation",
        "text":explanations[case["id"]]}


def stage(factory,execution,intent):
    """Explicit scripted candidate construction, never actual Director generation."""
    model=ScriptedDirectorModel([call("propose_settlement",intent,"stage-c010"),
        {"content":json.dumps(draft_data("phase_cemetery_visit",source_ids=("ex_arrival",)),ensure_ascii=False)}])
    record=DirectorRunner(factory,model,actions=DirectorActions(factory)).run(execution)
    if record.status!="draft_ready":raise AssertionError("fixed candidate could not be staged")
    return record


def review_sample(settings, case, arm, model):
    fixture=deepcopy(next(c for c in load_registry()["cases"] if c["id"]==case["fixture"]))
    database,execution,_,bundle=build_case(fixture)
    intent=candidate(case)
    if case["id"]=="unverified_rule":
        with database.work() as work:
            check=work.checks.for_turn("room-a",execution.claim.turn_id)[0]
        intent["steps"][0]["value"]["evidence"]=[{"kind":"check_result","id":check.check_id}]
    record=stage(database.work,execution,intent)
    proposal=record.staged_proposal
    context=review_context(database.work,execution,proposal)
    before=authoritative(database)
    contexts=SharedReviewContext(database.work,director_note(case)) if arm=="shared_review" else ContextManager(database.work)
    if arm not in ARMS:raise ValueError("unknown experiment arm")
    reviewer=SemanticReviewer(database.work,model,contexts=contexts,
        limits=ReviewLimits(max_model_calls=REVIEW_LIMIT))
    result={"case_id":case["id"], "arm":arm, "baseline_structural_pass":True,
        "baseline_approval":False, "proposal_hash":proposal.content_hash, "bundle_hash":bundle.bundle_hash,
        "profile":reviewer.profile.model_dump(mode="json"), "status":"not_started"}
    try:
        evaluation=reviewer.review(execution,context,proposal)
        result.update(status="decided",evaluation=evaluation.model_dump(mode="json"),verdict=evaluation.result.verdict)
    except Exception as error:
        result.update(status="stopped",error_type=type(error).__name__,error_code=getattr(error,"code","sample_failed"))
    result["world_unchanged"]=authoritative(database)==before
    if not result["world_unchanged"]:raise AssertionError("review experiment changed authoritative state")
    result["input_case_hash"]=digest({"fixture":fixture,"intent_template":candidate(case)})
    return result


def run_actual(settings,run_id,*,private_root=PRIVATE_ROOT):
    if not re.fullmatch(r"c010_[a-z0-9_]{1,55}",run_id):raise ValueError("explicit safe C-010 run ID required")
    frozen=registry()
    directory=Path(private_root)/run_id
    directory.parent.mkdir(parents=True,exist_ok=True)
    directory.mkdir(exist_ok=False)
    global_budget=CallBudget(GLOBAL_LIMIT,directory/"reservations.jsonl",timeout_seconds=frozen["timeout_seconds"])
    manifest={"run_id":run_id,"registry":frozen,"registry_hash":digest(frozen),"status":"running",
        "storage":"isolated_transactional_memory","actual_delivery":False,"raw_reasoning_saved":False,
        "review_samples":[],"journeys":[],"mode_precharges":{m:0 for m in MODES},"external_precharges":0}
    def save():
        manifest["external_precharges"]=global_budget.reserved
        write_json(directory/"manifest.json",manifest)
    def config_summary(config):
        return {"model":config.model,"thinking_mode":config.thinking_mode,
            "requested_temperature":config.temperature,"json_mode":config.json_mode,"timeout_seconds":config.timeout_seconds}
    manifest["role_configuration"]={m:{role:config_summary(config) for role,config in zip(ROLES,
        (mode_settings(settings,m).director,mode_settings(settings,m).review,
         mode_settings(settings,m).narration,mode_settings(settings,m).review))} for m in MODES}
    save()
    for i,case in enumerate(frozen["cases"]):
        for mode in (MODES if i%2==0 else MODES[::-1]):
            selected=mode_settings(settings,mode)
            for arm in (ARMS if i%2==0 else ARMS[::-1]):
                sample_id=mode+"_"+case["id"]+"_"+arm
                budget=ModeBudget(mode,global_budget,REVIEW_LIMIT)
                model=CapturedModel(selected.review,"semantic_review",sample_id,directory,budget)
                try:
                    result=review_sample(selected,case,arm,model)
                except Exception as error:
                    result={"case_id":case["id"],"arm":arm,"status":"setup_failed","error_type":type(error).__name__}
                result.update(sample_id=sample_id,mode=mode,external_precharges=budget.reserved)
                write_json(directory/(sample_id+"_evidence.json"),result)
                manifest["review_samples"].append(result)
                manifest["mode_precharges"][mode]+=budget.reserved
                save()
    for i,trajectory in enumerate(journeys()["trajectories"][1:]):
        for mode in (MODES if i%2==0 else MODES[::-1]):
            selected=mode_settings(settings,mode)
            sample_id=mode+"_journey_"+trajectory["id"]
            budget=ModeBudget(mode,global_budget,JOURNEY_LIMIT)
            models=[]
            def builder(f,case):
                configs=(selected.director,selected.review,selected.narration,selected.review)
                models.extend(CapturedModel(config,role,sample_id,directory,budget) for role,config in zip(ROLES,configs))
                return tuple(models)
            result={"sample_id":sample_id,"mode":mode,"trajectory_id":trajectory["id"]}
            try:
                database=MemoryDatabase()
                value=run_trajectory(database.work,selected,trajectory,builder,
                    save=lambda name,value:write_json(directory/(mode+"_journey_"+name+"_evidence.json"),value))
                result.update(status="observed",result=value)
            except Exception as error:
                result.update(status="interrupted",error_type=type(error).__name__)
            result["external_precharges"]=budget.reserved
            result["role_calls"]={role:len(model.calls) for role,model in zip(ROLES,models)}
            manifest["journeys"].append(result)
            manifest["mode_precharges"][mode]+=budget.reserved
            save()
    manifest["status"]="observed"
    save()
    return directory,manifest
