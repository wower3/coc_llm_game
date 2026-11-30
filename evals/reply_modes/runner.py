"""Same frozen inputs in disabled/default thinking groups with independent caps."""

from dataclasses import replace
import json
from pathlib import Path
import re
import threading

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.vertical_slice.runner import CapturedModel, ROLES, load_registry, run_trajectory
from src_test.domain.game.director import DirectorModelError
from src_test.domain.scenario.preparation import digest
from tests.fakes_runtime import MemoryDatabase


MODES = ("provider_default", "disabled")
PER_MODE_LIMIT = 20
GLOBAL_LIMIT = 40


def registry():
    base = load_registry()
    if digest(base)!="88d2ff982c8cefb82e1437e5b95d15fefbec7ad90f1725b4cb38cfc9ed3d3459":
        raise ValueError("C-009 frozen input registry changed")
    return {"suite_version":"c012-reply-modes-1","source_registry_hash":digest(base),
        "bundle_hash":base["bundle_hash"],"trajectories":base["trajectories"][1:],"modes":MODES,
        "per_mode_call_limit":PER_MODE_LIMIT,"global_call_limit":GLOBAL_LIMIT,"timeout_seconds":1200,
        "role_configuration_policy":"same_requested_parameters_except_thinking_switch",
        "effective_temperature":"ignored_in_thinking_not_a_controlled_sampling_comparison",
        "repetitions":1,"actual_delivery":False,"semantic_review":"development_agent_after_capture"}


def selected_registry(followup_of=None, *, private_root=PRIVATE_ROOT):
    value=registry()
    if followup_of is None:
        return value
    if not re.fullmatch(r"c012_[a-z0-9_]{1,55}",followup_of):
        raise ValueError("safe parent run ID required")
    parent=json.loads((Path(private_root)/followup_of/"manifest.json").read_text(encoding="utf-8"))
    if parent["status"]!="observed" or parent["registry"]["suite_version"]!="c012-reply-modes-1" or digest(parent["registry"])!=parent["registry_hash"]:
        raise ValueError("followup needs complete original frozen observations")
    counts=parent["mode_precharges"]
    journal=Path(private_root)/followup_of/"reservations.jsonl"
    lines=journal.read_text(encoding="utf-8").splitlines() if journal.exists() else []
    if len(lines)!=sum(counts.values()) or sum(counts.values())!=parent["external_precharges"]:
        raise ValueError("parent reservation journal disagrees")
    limit=min(6,*(PER_MODE_LIMIT-counts[mode] for mode in MODES),
              (GLOBAL_LIMIT-parent["external_precharges"])//2)
    if limit<=0:
        raise ValueError("no equal paired budget remains")
    value.update(suite_version="c012-reply-modes-2",followup_of=followup_of,
        parent_registry_hash=parent["registry_hash"],previous_mode_precharges=counts,
        trajectories=[value["trajectories"][1]],per_mode_call_limit=limit,global_call_limit=2*limit,
        timeout_seconds=600,cumulative_task_limit=GLOBAL_LIMIT,cumulative_per_mode_limit=PER_MODE_LIMIT)
    return value


def plan(followup_of=None):
    value=selected_registry(followup_of)
    return {"suite_version":value["suite_version"],"registry_hash":digest(value),"modes":MODES,
        "case_count_per_mode":len(value["trajectories"]),"global_call_limit":value["global_call_limit"],
        "per_mode_call_limit":value["per_mode_call_limit"],
        "model_called":False,"raw_reasoning_saved":False}


class ModeBudget:
    def __init__(self, mode, global_budget, limit=PER_MODE_LIMIT):
        self.mode,self.global_budget=mode,global_budget
        self.limit=limit
        self.reserved=0
        self.lock=threading.Lock()

    def reserve(self,sample_id,messages,tools):
        with self.lock:
            if self.reserved>=self.limit:
                raise DirectorModelError(code="mode_evaluation_budget")
            number=self.global_budget.reserve(self.mode+"_"+sample_id,messages,tools)
            self.reserved+=1
            return number


def mode_settings(settings, mode):
    return replace(settings,director=replace(settings.director,thinking_mode=mode),
        review=replace(settings.review or settings.director,thinking_mode=mode),
        narration=replace(settings.narration or settings.director,thinking_mode=mode),
        preparation=replace(settings.preparation or settings.director,thinking_mode=mode))


def run_actual(settings,run_id,*,private_root=PRIVATE_ROOT,followup_of=None):
    if not re.fullmatch(r"c012_[a-z0-9_]{1,55}",run_id):
        raise ValueError("explicit C-012 run ID required")
    frozen=selected_registry(followup_of,private_root=private_root)
    directory=Path(private_root)/run_id
    directory.parent.mkdir(parents=True,exist_ok=True)
    directory.mkdir(exist_ok=False)
    if followup_of is not None:
        claim=Path(private_root)/followup_of/"followup_claim.json"
        with claim.open("x",encoding="utf-8") as stream:
            json.dump({"run_id":run_id,"limit":frozen["global_call_limit"],"registry_hash":digest(frozen)},stream)
    global_budget=CallBudget(frozen["global_call_limit"],directory/"reservations.jsonl",timeout_seconds=frozen["timeout_seconds"])
    budgets={mode:ModeBudget(mode,global_budget,frozen["per_mode_call_limit"]) for mode in MODES}
    manifest={"run_id":run_id,"registry":frozen,"registry_hash":digest(frozen),"status":"running",
        "storage":"transactional_memory_double","provider":"actual_configured_models","actual_delivery":False,
        "raw_reasoning_saved":False,"samples":[],"semantic_review":"pending"}
    manifest["role_configuration"]={mode:{name:{"model":getattr(mode_settings(settings,mode),name).model,
        "thinking_mode":mode,"requested_temperature":getattr(mode_settings(settings,mode),name).temperature,
        "json_mode":getattr(mode_settings(settings,mode),name).json_mode,
        "timeout_seconds":getattr(mode_settings(settings,mode),name).timeout_seconds}
        for name in ("director","review","narration")} for mode in MODES}
    write_json(directory/"manifest.json",manifest)
    for trajectory in frozen["trajectories"]:
        for mode in MODES:
            selected=mode_settings(settings,mode)
            config=(selected.director,selected.review,selected.narration,selected.review)
            sample_id=mode+"_"+trajectory["id"]
            models=[]
            def builder(f,case):
                models.extend(CapturedModel(item,role,sample_id,directory,budgets[mode])
                              for role,item in zip(ROLES,config))
                return tuple(models)
            sample={"mode":mode,"trajectory_id":trajectory["id"]}
            try:
                database=MemoryDatabase()
                result=run_trajectory(database.work,selected,trajectory,builder,
                    save=lambda name,value:write_json(directory/(mode+"_"+name+"_evidence.json"),value))
                sample.update(status="observed",result=result)
            except Exception as error:
                sample.update(status="interrupted",error_type=type(error).__name__)
            sample["external_calls"]={role:len(model.calls) for role,model in zip(ROLES,models)}
            sample["reasoning_observations"]={role:{"responses":sum(c.get("status")=="returned" for c in model.calls),
                "with_reasoning_content":sum(bool(c.get("reply",{}).get("reasoning_present")) for c in model.calls),
                "reported_reasoning_tokens":sum(c.get("reply",{}).get("reasoning_tokens") or 0 for c in model.calls)}
                for role,model in zip(ROLES,models)}
            manifest["samples"].append(sample)
            manifest["external_precharges"]=global_budget.reserved
            manifest["mode_precharges"]={key:value.reserved for key,value in budgets.items()}
            if followup_of is not None:
                manifest["cumulative_mode_precharges"]={key:frozen["previous_mode_precharges"][key]+value.reserved
                                                        for key,value in budgets.items()}
            write_json(directory/"manifest.json",manifest)
    manifest["status"]="observed"
    write_json(directory/"manifest.json",manifest)
    return directory,manifest
