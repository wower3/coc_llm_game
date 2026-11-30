"""Opt-in PDF tool-recovery observations; injected invalid calls then a real Director."""
import argparse
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.evaluate_scene_consistency import CapturedModel, InjectedCandidate
from scripts.playtest import provision
from scripts.playtest_pdf import load_room_trial
from scripts.playtest_scene_connections import load_connections, install_connections
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.contracts import PlayerCommand
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.opening_service import OpeningService
from src_test.service.room_state_service import RoomStateService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.test_director_actions import call


CASES = ("entity_reference", "nested_scene", "room_search_cursor", "script_arguments")


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--supplement",action="store_true",help="record one six-call supplement after the original 24-call run")
    parser.add_argument("--output",type=Path,default=Path(".local/test_results/tool_contracts_20261120/live"))
    args=parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"cases":CASES,"cap":24,"thinking":"provider_default","protocol":29,
            "injected_failures":True,"main_room_actions":0,"execute_required":True}));return
    args.output.mkdir(parents=True,exist_ok=True)
    if (args.output/"ledger.json").exists() and not args.resume:raise ValueError("existing evaluation ledger must not be overwritten")
    root=Path(__file__).resolve().parents[1]
    bundle=load_room_trial(root,Path.home()/"Downloads",public_room_directory=True)
    topology=load_connections(root,bundle)
    database=MemoryDatabase()
    with TemporaryDirectory() as temp:
        owner,room,_,_=provision(Path(temp),database.work,AuthService(database.work,ScryptPasswords()),
            SessionService(database.work),OpeningService(database.work),bundle)
    actor=next(iter(database.data["controls"].values())).character_id
    with database.work() as work:
        install_connections(work,owner,room,bundle,topology)
        editor=RoomStateService.for_initialization(work,owner,room,expected_state_version=1)
        row=editor.character(actor)
        editor.update_character(actor,row.value.current.model_copy(update={"location_id":"location_neighborhood"}),expected_version=row.version)
        work.commit()
    base=deepcopy(database.data)
    original=load_settings()
    settings=replace(original,director=replace(original.director,thinking_mode="provider_default"),
                     review=replace(original.review or original.director,thinking_mode="provider_default"))
    ledger={"task":"CHG-186","cap":24,"calls":[],"cases":[],"bundle_hash":bundle.bundle_hash,
            "protocol":29,"thinking":"provider_default","test_kind":"injected failures followed by actual model recovery"}
    if args.resume:
        ledger=json.loads((args.output/"ledger.json").read_text(encoding="utf-8"))
        if ledger["cap"] not in (24,30) or ledger["bundle_hash"]!=bundle.bundle_hash:raise ValueError("evaluation binding changed")
    if args.supplement:
        if not args.resume or ledger["cap"]!=24 or len(ledger["calls"])!=24:
            raise ValueError("supplement requires the recorded exhausted original run")
        ledger["budget_changes"]=[{"from":24,"to":30,"spent_before":24,"reason":
            "CHG-186 authorized recovery verification: five injected-message protocol failures retained; script parameter corrected but delivery stopped at original cap. One six-call supplement; no reset."}]
        ledger["cap"]=30
        (args.output/"ledger.json").write_text(json.dumps(ledger,ensure_ascii=False,indent=2),encoding="utf-8")
    for key in CASES:
        if any(row["case"]==key and row["status"]=="completed" for row in ledger["cases"]):continue
        for suffix in ("game.json","injected.json"):
            prior=args.output/(key+"."+suffix)
            if prior.exists():
                archive=args.output/"attempts";archive.mkdir(exist_ok=True)
                destination=archive/(key+"_before_call_"+str(len(ledger["calls"])+1)+"."+suffix)
                if destination.exists():raise ValueError("existing failed-attempt attachment must be retained")
                destination.write_bytes(prior.read_bytes())
        database.data=deepcopy(base)
        jobs=JobService(database.work)
        turn=TurnService(database.work).submit(owner,room,actor,PlayerCommand(command_id="contracts-"+key,
            expected_state_version=2,message="我暂时留在附近街区，整理接下来要问居民的问题，先不交谈，也不做检定。"))
        execution=JobExecution(jobs,jobs.claim(room,job_id(room,turn.turn_id,"director"),worker_id="tool-contracts-eval",ttl_seconds=900))
        if key=="entity_reference":
            injected=[call("find_scenario",{"collection":"entities","text":"奥黛尔"},"find-person"),
                      call("read_record",{"ref":"npc_odell"},"bad-record-ref")]
        elif key=="nested_scene":
            injected=[call("propose_turn",{"settlement":{"facts":"调查员仍在附近街区，整理接下来要问的问题。",
                "scene_after":"附近街区"},"scene_after":"附近街区","reply":"你在路边停留，先理清接下来要问的问题。",
                "evidence":["neighborhood"]},"bad-root-field")]
        elif key=="room_search_cursor":
            injected=[call("find_scenario",{"collection":"excerpts","after":2},"bad-cursor")]
        else:
            injected=[call("skill",{"name":"memory"},"load-memory"),
                      call("run_script",{"script":"filter_memory_sources","arguments":{"limit":21}},"bad-script-limit")]
        (args.output/(key+".injected.json")).write_text(json.dumps(injected,ensure_ascii=False,indent=2),encoding="utf-8")
        start=len(ledger["calls"])
        director=InjectedCandidate(CapturedModel(settings.director,ledger,args.output,key+":director"),injected,database)
        reviewer=CapturedModel(settings.review,ledger,args.output,key+":review")
        harness=assemble_harness(database.work,settings,director_model=director,review_model=reviewer,
            narration_model=ScriptedDirectorModel([]),output_model=ScriptedDirectorModel([]),director_semantic_version=29,
            budget_multiplier=2,mount_runtime_knowledge=False,mount_memory=key=="script_arguments",
            mount_knowledge_sharing=False,direct_investigator_value=True)
        result={"case":key,"injected_program_calls":len(injected)}
        try:
            run=harness.reviewed_director.run(execution)
            result.update(status=run.status,location=database.data["states"][(room,"character",actor)].payload["current"]["location_id"])
            saved={table:{str(k):v.model_dump(mode="json") if hasattr(v,"model_dump") else str(v)
                          for k,v in database.data[table].items()} for table in ("states","turns","events","outbox")}
            (args.output/(key+".game.json")).write_text(json.dumps(saved,ensure_ascii=False),encoding="utf-8")
        except Exception as error:
            result.update(status="exception",error_type=type(error).__name__)
        result["provider_calls"]=len(ledger["calls"])-start
        ledger["cases"].append(result);reviewer.save()
        print(json.dumps(result,ensure_ascii=False),flush=True)
        if ledger["calls"] and ledger["calls"][-1].get("code")=="DirectorModelUnavailable":break


if __name__=="__main__":main()
