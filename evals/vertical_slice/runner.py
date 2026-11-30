"""Constructed new-game journeys through official services, with private evidence.

This module is evaluation tooling. Cases/rubrics never reach model messages.
No default model, database writes or player transport occur when listing a plan.
"""

from copy import deepcopy
import json
from pathlib import Path
import re
import time

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from src_test.adapter.runtime_services import assemble_harness
from src_test.domain.game.director import DirectorModelError, DirectorProtocolError
from src_test.domain.scenario.preparation import digest
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.model_messages import redact_messages
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom


REGISTRY = Path(__file__).with_name("cases.json")
ROLES = ("director", "semantic_review", "narrator", "output_review")


def load_registry():
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if (registry["suite_version"] != "c009-vertical-2" or registry["global_call_limit"] != 36
            or registry["timeout_seconds"] != 1200 or registry["max_ticks_per_step"] != 4
            or registry["max_confirmations_per_step"] != 1 or registry["confirmation_decision"] != "cancel"):
        raise ValueError("unexpected frozen evaluation policy")
    ids = [t["id"] for t in registry["trajectories"]]
    step_ids = [step["id"] for t in registry["trajectories"] for step in t["steps"]]
    if (len(ids) != len(set(ids)) or len(step_ids) != len(set(step_ids)) or len(step_ids) != 3
            or any(not re.fullmatch(r"[a-z0-9_]{1,64}",value) for value in ids+step_ids)):
        raise ValueError("invalid frozen journey identity")
    return registry


def plan():
    registry = load_registry()
    return {"suite_version":registry["suite_version"], "registry_hash":digest(registry),
        "trajectory_ids":[t["id"] for t in registry["trajectories"]], "steps":3,
        "external_call_limit":registry["global_call_limit"], "model_called":False,
        "storage":"memory_for_actual_model_separate_from_mysql_protocol_tests", "transport":"not_implemented"}


class CapturedModel:
    def __init__(self, settings, role, trajectory, directory, budget):
        self.delegate = CompatibleDirectorModel(settings)
        self.model, self.configuration_hash, self.timeout_seconds = (
            self.delegate.model, self.delegate.configuration_hash, self.delegate.timeout_seconds)
        self.role, self.trajectory, self.directory, self.budget = role, trajectory, directory, budget
        self.calls = []

    def respond(self, messages, tools):
        reservation = self.budget.reserve(self.trajectory+"_"+self.role, messages, tools)
        row = {"reservation":reservation, "messages":redact_messages(messages), "request_hash":digest(messages),
               "tools":deepcopy(tools), "status":"reserved"}
        self.calls.append(row)
        path = self.directory/(self.trajectory+"_"+self.role+".json")
        def save():
            write_json(path,{"role":self.role, "configuration_hash":self.configuration_hash,
                             "model":self.model, "calls":self.calls})
        save()  # Capture before invoking: failed/ambiguous requests remain evidence.
        started = time.monotonic()
        try:
            reply = self.delegate.respond(messages, tools)
            row.update(status="returned", reply=reply.model_dump(mode="json"))
            return reply
        except Exception as error:
            row.update(status="failed", error_type=type(error).__name__,
                       error_code=getattr(error,"code","model_request_failed"))
            if isinstance(error,(DirectorModelError,DirectorProtocolError)) and error.diagnostics:
                row["error_diagnostics"]=error.diagnostics
            raise
        finally:
            row["elapsed_seconds"] = round(time.monotonic()-started,3)
            diagnostics=getattr(self.delegate,'last_transport_diagnostics',{})
            if isinstance(diagnostics,dict) and diagnostics:
                row['transport_diagnostics']=DirectorModelError(diagnostics=diagnostics).diagnostics
            save()


def prepare_room(factory):
    f = NewOpeningRoom(factory)
    try:
        data = f.spec.model_dump(mode="json")
        data["title"] = "C-009 构造调查员快照；不代表新的剧本确认"
        data["characters"][0]["sheet"].update(name="构造调查员", attributes={"strength":55,"dexterity":60,
            "constitution":50,"intelligence":65,"power":50,"education":60,"size":55,"appearance":60},
            skills={"charm":60,"persuade":55,"spot_hidden":55,"psychology":45,"listen":50,"credit_rating":30})
        data["npcs"][0]["value"].update(name="梅洛迪亚斯·杰弗逊",
            keeper_notes=["是否愿意交谈、透露什么信息须依据原文和实际交互；开局没有取得线索。"])
        f.spec = type(f.spec).model_validate(data)
        f.prepare()
        response = f.initialize()
        if response.status_code != 200:
            raise RuntimeError("new-room opening rejected")
        return f
    except Exception:
        f.client.close()
        raise


def snapshot(factory, room, turn_id):
    with factory() as work:
        session = work.sessions.get(room)
        events = work.events.list(room,limit=1000)
        states = [row for namespace in ("world","character","npc","inventory","progress","knowledge","director")
                  for row in work.states.list(room,namespace,limit=1000)]
        jobs = [job for kind in ("director","narration","publication")
                if (job:=work.jobs.for_turn(room,turn_id,kind)) is not None]
        messages = []
        narration = next((job for job in jobs if job.kind=="narration"),None)
        if narration and narration.result_refs.get("approved_narration_id"):
            publication = next((job for job in jobs if job.kind=="publication"),None)
            if publication:
                messages = [work.outbox.get(room,value) for key,value in publication.input_refs.items() if key.startswith("message_")]
        return {"session":session.model_dump(mode="json"), "events":[e.model_dump(mode="json") for e in events],
            "states":[s.model_dump(mode="json") for s in states], "jobs":[j.model_dump(mode="json") for j in jobs],
            "messages":[m.model_dump(mode="json") for m in messages if m is not None]}


def run_trajectory(factory, settings, trajectory, models_builder, *, save=None):
    registry = load_registry()
    f = prepare_room(factory)
    results = []
    try:
        if f.bundle.bundle_hash != registry["bundle_hash"]:
            raise ValueError("confirmed evaluation source changed")
        models = models_builder(f,trajectory)
        if len(models) != 4:
            raise ValueError("four separate role models required")
        harness = assemble_harness(factory,settings,director_model=models[0],review_model=models[1],
            narration_model=models[2],output_model=models[3],director_semantic_version=4)
        executor = harness.executor(worker_id="c009-"+trajectory["id"])
        for index,step in enumerate(trajectory["steps"]):
            version = f.rooms.room(f.player,f.room).state_version
            body = {"command_id":"c009-"+step["id"], "expected_state_version":version, "message":step["message"]}
            path = f.path+"/characters/"+f.character+"/commands"
            response = f.client.post(path,headers=f.player_headers,json=body)
            if response.status_code != 202:
                results.append({"step_id":step["id"],"status":"command_rejected","http_status":response.status_code})
                break
            turn_id = response.json()["turn_id"]
            repeated = f.client.post(path,headers=f.player_headers,json=body)
            if repeated.status_code != 202 or repeated.json() != response.json():
                raise AssertionError("formal command replay changed")
            confirmations = 0
            for tick in range(registry["max_ticks_per_step"]):
                view = f.client.get(f.path+"/turns/"+turn_id,headers=f.player_headers).json()
                if view["status"] == "waiting_input":
                    if confirmations >= registry["max_confirmations_per_step"]:
                        break
                    pending = view["pending"]
                    answer = f.client.post(f.path+"/turns/"+turn_id+"/confirmations",headers=f.player_headers,
                        json={"request_id":pending["request_id"],"expected_state_version":pending["expected_state_version"],
                              "decision":registry["confirmation_decision"]})
                    if answer.status_code != 200:
                        raise AssertionError("frozen synthetic cancellation failed")
                    confirmations += 1
                if not executor.run_once():
                    break
            view = f.client.get(f.path+"/turns/"+turn_id,headers=f.player_headers).json()
            evidence = snapshot(factory,f.room,turn_id)
            progress = next(s["payload"] for s in evidence["states"] if s["namespace"]=="progress")
            receipts = [e for e in evidence["events"] if e["turn_id"]==turn_id and e["payload"].get("record_type")=="settlement_receipt"]
            step_result = {"step_id":step["id"],"status":view["status"],"processing":view["processing"],
                "confirmations_canceled":confirmations,"phase_matches":progress["confirmed_phase_id"]==registry["expected_phase"],
                "settlement_count":len(receipts),"prepared_messages":len(evidence["messages"]),
                "audience_matches":all(m["audience"]==[f.player.user_id] for m in evidence["messages"]),
                "source_event_ids_completed":progress["confirmed_event_definition_ids"],
                "evidence_hash":digest(evidence), "semantic_review":"pending", "actual_delivery":False}
            if view["status"] == "accepted" and index > 0:
                step_result["execution_boundary"] = "prior_output_not_delivered"
            # A new immutable snapshot proves a duplicate did not alter private counters either.
            replay = f.client.post(path,headers=f.player_headers,json=body)
            if replay.status_code != 202 or snapshot(factory,f.room,turn_id) != evidence:
                raise AssertionError("late command replay modified durable result")
            results.append(step_result)
            if save:
                save(trajectory["id"]+"_"+step["id"], {"input":body,"view":view,"snapshot":evidence,
                    "summary":step_result,"director_profile":harness.reviewed_director.director.profile.model_dump(mode="json"),
                    "review_profile":harness.reviewed_director.reviewer.profile.model_dump(mode="json"),
                    "narration_profile_hash":harness.narrator.profile_hash})
            if view["status"] != "completed" or view["processing"]["narration"] != "succeeded":
                break  # Do not reset or seed facts to force a trajectory to continue.
        return {"trajectory_id":trajectory["id"],"steps":results,"planned_steps":len(trajectory["steps"]),
                "room_created_via":"formal_http_and_trusted_opening","actual_delivery":False}
    finally:
        f.client.close()


def run_actual(settings, run_id, *, private_root=PRIVATE_ROOT):
    if not re.fullmatch(r"c009_[a-z0-9_]{1,56}",run_id):
        raise ValueError("explicit C-009 run identity required")
    registry = load_registry()
    directory = Path(private_root)/run_id
    directory.parent.mkdir(parents=True,exist_ok=True)
    directory.mkdir(exist_ok=False)  # No silent resumption/rebilling of an uncertain run.
    budget = CallBudget(registry["global_call_limit"],directory/"reservations.jsonl",
                        timeout_seconds=registry["timeout_seconds"])
    manifest = {"registry":registry,"registry_hash":digest(registry),"run_id":run_id,
        "storage":"transactional_memory_double","provider":"actual_configured_models",
        "actual_delivery":False,"trajectories":[],"status":"running","semantic_review":"pending"}
    role_settings = (settings.director,settings.review or settings.director,settings.narration or settings.director,
                     settings.review or settings.director)
    manifest["role_configuration"] = {role:{"model":config.model,"temperature":config.temperature,
        "timeout_seconds":config.timeout_seconds,"json_mode":config.json_mode} for role,config in zip(ROLES,role_settings)}
    write_json(directory/"manifest.json",manifest)
    try:
        for trajectory in registry["trajectories"]:
            database = MemoryDatabase()
            def models_builder(fixture,case):
                return tuple(CapturedModel(config,role,case["id"],directory,budget)
                             for role,config in zip(ROLES,role_settings))
            result = run_trajectory(database.work,settings,trajectory,models_builder,
                save=lambda name,value:write_json(directory/(name+"_evidence.json"),value))
            manifest["trajectories"].append(result)
            write_json(directory/"manifest.json",manifest)
        manifest["status"] = "observed"
    except Exception as error:
        manifest.update(status="interrupted",error_type=type(error).__name__)
    finally:
        manifest["external_precharges"] = budget.reserved
        write_json(directory/"manifest.json",manifest)
    return directory, manifest
