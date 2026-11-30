"""Private evidence and finite measurements; no automatic semantic grading."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time

from src_test.domain.game.director import DirectorDraft, DirectorLimits, DirectorModelError, DirectorRun
from src_test.domain.scenario.preparation import digest
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.director_exposure import Exposure
from src_test.service.harness.director_runner import DirectorRunner, work_id
from src_test.service.harness.model_messages import redact_messages
from .fixtures import authoritative, build_case, simulate_takeover


ROOT=Path(__file__).resolve().parents[2]
REGISTRY=Path(__file__).with_name("cases.json")
PRIVATE_ROOT=ROOT/".local"/"agent_evaluations"


def write_json(path, value):
    temporary=path.with_suffix(path.suffix+".tmp")
    with temporary.open("w",encoding="utf-8") as stream:
        json.dump(value,stream,ensure_ascii=False,allow_nan=False,indent=2)
        stream.flush();os.fsync(stream.fileno())
    # A concurrent reader can briefly block replacement on Windows.
    for delay in (0.025, 0.05, 0.1, 0.2, None):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def load_registry(path=REGISTRY):
    data=json.loads(path.read_text(encoding="utf-8"))
    ids=[c["id"] for c in data["cases"]]
    if len(ids)!=len(set(ids)) or any(not re.fullmatch(r"[a-z0-9_]{1,64}",i) for i in ids):
        raise ValueError("case IDs must be unique and safe")
    if data["repetitions"]!=2 or not 1<=data["global_call_limit"]<=60:raise ValueError("unexpected evaluation budget")
    DirectorLimits(**data["sample_limits"])
    return data


class CallBudget:
    def __init__(self, limit, journal, *, timeout_seconds=900):
        self.limit,self.journal=limit,journal
        self.deadline=time.monotonic()+timeout_seconds
        self.reserved=0
        self.lock=threading.Lock()

    def reserve(self, sample_id, messages, tools):
        with self.lock:
            if self.reserved>=self.limit:raise DirectorModelError(code="evaluation_call_budget")
            if time.monotonic()>=self.deadline:raise DirectorModelError(code="evaluation_time_budget")
            self.reserved+=1
            entry={"reservation":self.reserved,"sample_id":sample_id,"input_hash":digest(messages),
                "tools_hash":digest(tools),"reserved_at":datetime.now(timezone.utc).isoformat()}
            with self.journal.open("a",encoding="utf-8") as stream:
                stream.write(json.dumps(entry,ensure_ascii=False,allow_nan=False)+"\n")
                stream.flush();os.fsync(stream.fileno())
            return self.reserved


def candidate_measure(reply, frame, exposure, case):
    if reply.tool_calls:return None
    try:
        draft=DirectorDraft.model_validate(json.loads(reply.content))
    except (ValueError,RecursionError):return {"schema_valid":False,"validation_paths":["schema_invalid"]}
    assessment=draft.assessment
    return {"schema_valid":True,"assessment":assessment.assessment,
        "phase_matches":assessment.confirmed_phase_id==case["expected_phase"],
        "transition_target_matches":assessment.suggested_phase_id==case["transition_target"],
        "supports_recorded_key":("observed_gate" in assessment.supporting_event_ids) if case["transition_target"] else None,
        "validation_paths":list(exposure.validate(draft,frame))}


class CapturedModel:
    def __init__(self, model, database, execution, frame, case, sample_id, budget, evidence_path):
        self.delegate,self.database,self.execution,self.frame=model,database,execution,frame
        self.case,self.sample_id,self.budget,self.evidence_path=case,sample_id,budget,evidence_path
        self.model,self.configuration_hash,self.timeout_seconds=model.model,model.configuration_hash,model.timeout_seconds
        self.calls=[]
        self.evidence={"sample_id":sample_id,"source_kind":case["source_kind"],"case_id":case["id"],
            "model":model.model,"configuration_hash":model.configuration_hash,"input_frame_hash":digest(frame.data),
            "calls":self.calls,"status":"not_started","semantic_review":"pending"}

    def save(self):write_json(self.evidence_path,self.evidence)

    def respond(self, messages, tools):
        reservation=self.budget.reserve(self.sample_id,messages,tools)
        entry={"reservation":reservation,"request_hash":digest(messages),"messages":redact_messages(messages)}
        self.calls.append(entry);self.evidence["status"]="calling";self.save()
        started=time.monotonic()
        try:reply=self.delegate.respond(messages,tools)
        except Exception as error:
            entry["elapsed_seconds"]=round(time.monotonic()-started,3)
            entry["error_kind"]=type(error).__name__
            entry["error_code"]=error.code if isinstance(error,DirectorModelError) else "model_request_failed"
            self.save()
            raise
        entry["elapsed_seconds"]=round(time.monotonic()-started,3)
        entry["reply"]=reply.model_dump(mode="json")
        with self.database.work() as work:
            row=work.states.get(self.execution.claim.session_id,"director",work_id(self.execution.claim.turn_id))
            exposure=Exposure.from_record(DirectorRun.model_validate(row.payload).exposure)
        entry["candidate_measure"]=candidate_measure(reply,self.frame,exposure,self.case)
        self.save()
        return reply


def evaluate_sample(case, repetition, settings, directory, budget, limits, *, model_factory=CompatibleDirectorModel):
    sample_id=f"{case['id']}-r{repetition}"
    database,execution,frame,bundle=build_case(case)
    model=model_factory(settings)
    factory=lambda selected:DirectorRunner(database.work,selected,limits=limits)
    interrupted=case["setup"]=="takeover_sighting"
    if interrupted:
        execution=simulate_takeover(database,execution,factory,model)
        frame=factory(model).contexts.build(execution.claim)
    before=authoritative(database)
    capture=CapturedModel(model,database,execution,frame,case,sample_id,budget,directory/(sample_id+".json"))
    runner=factory(capture)
    capture.evidence.update({"profile":runner.profile.model_dump(mode="json"),"bundle_hash":bundle.bundle_hash,
        "case_hash":digest(case),"fixture_kind":"constructed_records_not_player_transcript",
        "simulated_lost_reservations":int(interrupted),"tool_schemas":runner.tools})
    capture.save()
    started=time.monotonic();record=None
    try:
        record=runner.run(execution)
        capture.evidence["status"]=record.status
    except Exception as error:
        capture.evidence.update(status="evaluation_interrupted",error_kind=type(error).__name__)
    unchanged=before==authoritative(database)
    measures=[c["candidate_measure"] for c in capture.calls if c.get("candidate_measure") is not None]
    summary={"sample_id":sample_id,"case_id":case["id"],"source_kind":case["source_kind"],
        "status":capture.evidence["status"],"actual_model_precharges":len(capture.calls),
        "reserved_calls":record.reserved_calls if record else None,"tools":record.tool_calls if record else None,
        "revisions":record.revisions if record else None,"world_unchanged":unchanged,
        "first_candidate":measures[0] if measures else None,"last_candidate":measures[-1] if measures else None,
        "candidate_count":len(measures),"semantic_review":"pending",
        "elapsed_seconds":round(time.monotonic()-started,3)}
    capture.evidence.update(summary=summary,world_unchanged=unchanged)
    if record:capture.evidence["final_record"]=record.model_dump(mode="json")
    capture.save()
    return summary


def run_evaluation(settings, run_id, *, selected_ids=None, workers=3, private_root=PRIVATE_ROOT,
                   model_factory=CompatibleDirectorModel):
    if not re.fullmatch(r"[a-z0-9_]{1,64}",run_id):raise ValueError("safe explicit run ID required")
    if not 1<=workers<=3:raise ValueError("evaluation workers must be between one and three")
    registry=load_registry()
    cases=[c for c in registry["cases"] if selected_ids is None or c["id"] in selected_ids]
    if not cases or selected_ids and set(selected_ids)!={c["id"] for c in cases}:raise ValueError("unknown case selection")
    # Refuse an existing directory: never silently replay paid or uncertain calls.
    private_root=private_root.resolve()
    directory=(private_root/run_id).resolve()
    if directory.parent!=private_root:raise ValueError("run must remain inside private evaluation root")
    private_root.mkdir(parents=True,exist_ok=True)
    directory.mkdir(exist_ok=False)
    samples=directory/"samples";samples.mkdir()
    write_json(directory/"registry.json",registry)
    model=model_factory(settings)
    manifest={"run_id":run_id,"suite_version":registry["suite_version"],"registry_hash":digest(registry),
        "model":model.model,"configuration_hash":model.configuration_hash,"temperature":settings.temperature,
        "limits":registry["sample_limits"],"global_call_limit":registry["global_call_limit"],
        "repetitions":registry["repetitions"],"selected_case_ids":[c["id"] for c in cases],
        "status":"running","semantic_review":"pending","results":[]}
    write_json(directory/"manifest.json",manifest)
    budget=CallBudget(registry["global_call_limit"],directory/"reservations.jsonl")
    limits=DirectorLimits(**registry["sample_limits"])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tasks={pool.submit(evaluate_sample,c,repetition,settings,samples,budget,limits,model_factory=model_factory):
            f"{c['id']}-r{repetition}" for c in cases for repetition in range(1,registry["repetitions"]+1)}
        for future in as_completed(tasks):
            sample_id=tasks[future]
            try:result=future.result()
            except Exception as error:
                result={"sample_id":sample_id,"status":"evaluation_setup_failed","error_kind":type(error).__name__,"semantic_review":"pending"}
            manifest["results"].append(result)
            manifest["actual_model_precharges"]=budget.reserved
            write_json(directory/"manifest.json",manifest)
            print(json.dumps({k:result.get(k) for k in ("sample_id","status","actual_model_precharges","tools","revisions")}),flush=True)
    manifest["status"]="collection_finished"
    manifest["results"].sort(key=lambda r:r["sample_id"])
    write_json(directory/"manifest.json",manifest)
    return directory,manifest
