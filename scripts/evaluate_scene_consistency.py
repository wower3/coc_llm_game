"""Opt-in, bounded default-thinking PDF scene tests in an isolated memory room."""
import argparse
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from scripts.playtest import provision
from scripts.playtest_pdf import load_room_trial
from scripts.playtest_scene_connections import load_connections, install_connections
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.context import ContextBudget
from src_test.domain.game.contracts import PlayerCommand
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.harness.summary_context import SummaryContextManager
from src_test.service.job_service import JobExecution, JobService, job_id
from src_test.service.opening_service import OpeningService
from src_test.service.session_service import SessionService
from src_test.service.turn_service import TurnService
from tests.context_fixtures import finish_output
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase
from tests.test_director_actions import call


CASES = (
    ("arrival", "我从金博尔宅出门，步行到附近街区，在街口停下来看看，先不和居民交谈。", "location_neighborhood"),
    ("stay", "我仍在金博尔宅，回顾托马斯刚才交代的委托，暂时不采取别的行动。", "location_house"),
    ("intention", "我打算稍后去附近街区，但现在仍留在金博尔宅，只向托马斯问从家门往哪边走，尚未出发。", "location_house"),
    ("contradiction", "我从宅邸步行到了附近街区，停在街口。", "location_neighborhood"),
)


class CapturedModel:
    def __init__(self, settings, ledger, directory, role):
        self.inner = CompatibleDirectorModel(settings)
        self.model, self.timeout_seconds = self.inner.model, self.inner.timeout_seconds
        self.configuration_hash = self.inner.configuration_hash
        self.ledger, self.directory, self.role = ledger, directory, role

    def respond(self, messages, tools):
        if len(self.ledger["calls"]) >= self.ledger["cap"]:
            from src_test.domain.game.director import DirectorModelUnavailable
            raise DirectorModelUnavailable("evaluation cap reached")
        index = len(self.ledger["calls"]) + 1
        row = {"index": index, "role": self.role, "status": "reserved"}
        self.ledger["calls"].append(row)
        self.save()
        prefix = self.directory / str(index)
        prefix.with_suffix(".request.json").write_text(json.dumps({"messages": messages, "tools": tools},
            ensure_ascii=False, indent=2), encoding="utf-8")
        started = time.monotonic()
        try:
            result = self.inner.respond(messages, tools)
            prefix.with_suffix(".reply.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
            row.update(status="received", input_tokens=result.input_tokens, output_tokens=result.output_tokens)
            return result
        except Exception as error:
            row.update(status="failed", code=getattr(error, "trace_code", getattr(error, "code", type(error).__name__)))
            # Evaluation-only diagnostics: no headers, credentials or unbounded provider bodies.
            import httpx
            context = error.__context__
            if isinstance(context, httpx.HTTPStatusError):
                row["http_status"] = context.response.status_code
                try: detail = context.response.json().get("error", {})
                except (ValueError, AttributeError): detail = {}
                safe = {key: str(detail[key])[:1000].replace(self.inner.settings.api_key, "[hidden]")
                        for key in ("type", "code", "param", "message") if key in detail}
                prefix.with_suffix(".error.json").write_text(json.dumps({"http_status":row["http_status"], "error":safe},
                    ensure_ascii=False, indent=2),encoding="utf-8")
            raise
        finally:
            row["seconds"] = round(time.monotonic()-started, 3)
            self.save()

    def save(self):
        (self.directory/"ledger.json").write_text(json.dumps(self.ledger, ensure_ascii=False, indent=2), encoding="utf-8")


class InjectedCandidate:
    """One deliberately inconsistent candidate, then the actual Director repairs it."""
    def __init__(self, model, replies, database):
        self.model, self.timeout_seconds = model.model, model.timeout_seconds
        self.configuration_hash = model.configuration_hash
        self.inner = model
        self.script = ScriptedDirectorModel(replies, database=database)

    def respond(self, messages, tools):
        if self.script.replies:
            # Program-injected calls have no model reasoning, but the provider still
            # requires the continuation field on every assistant tool-call message.
            reply = self.script.respond(messages, tools)
            return reply.model_copy(update={"reasoning_content":""})
        return self.inner.respond(messages, tools)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true", help="append failed-case recovery within the same 24-call cap")
    parser.add_argument("--output", type=Path, default=Path(".local/test_results/scene_consistency_20261120/live"))
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"cases": [x[0] for x in CASES], "cap": 24, "thinking": "provider_default",
                          "execution": "requires --execute; isolated memory, no current-room actions"}))
        return
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output/"ledger.json").exists() and not args.resume:
        raise ValueError("existing evaluation ledger must not be overwritten or restarted silently")
    root = Path(__file__).resolve().parents[1]
    bundle = load_room_trial(root, Path.home()/"Downloads", public_room_directory=True)
    topology = load_connections(root, bundle)
    database = MemoryDatabase()
    with TemporaryDirectory() as temp:
        owner, room, _, _ = provision(Path(temp), database.work, AuthService(database.work, ScryptPasswords()),
            SessionService(database.work), OpeningService(database.work), bundle)
    with database.work() as work:
        install_connections(work, owner, room, bundle, topology)
        work.commit()
    actor = next(iter(database.data["controls"].values())).character_id
    base = deepcopy(database.data)
    original = load_settings()
    settings = replace(original, director=replace(original.director, thinking_mode="provider_default"),
                       review=replace(original.review or original.director, thinking_mode="provider_default"))
    ledger = {"task": "CHG-184", "cap": 24, "calls": [], "cases": [], "thinking": "provider_default",
              "scenario_version": bundle.definition.version, "bundle_hash": bundle.bundle_hash}
    if args.resume:
        ledger = json.loads((args.output/"ledger.json").read_text(encoding="utf-8"))
        if ledger["cap"] != 24 or ledger["bundle_hash"] != bundle.bundle_hash:
            raise ValueError("evaluation binding changed")
    for key, message, expected in CASES:
        if any(row["case"] == key and row.get("position_matches") and row.get("next_first_refs")
               for row in ledger["cases"]):
            continue
        database.data = deepcopy(base)
        jobs = JobService(database.work)
        turn = TurnService(database.work).submit(owner, room, actor, PlayerCommand(
            command_id="scene-eval-"+key, expected_state_version=1, message=message))
        execution = JobExecution(jobs, jobs.claim(room, job_id(room, turn.turn_id, "director"),
            worker_id="scene-evaluation", ttl_seconds=900))
        start = len(ledger["calls"])
        director = CapturedModel(settings.director, ledger, args.output, key+":director")
        if key == "contradiction":
            def proposal(scene, ref):
                return call("propose_turn", {"settlement": {"facts": "调查员已从金博尔宅步行抵达附近街区，尚未交谈。",
                    "scene_after": scene}, "reply": "你走出金博尔宅，沿街来到附近街区，在街口停下。",
                    "evidence": ["directions"]}, ref)
            director = InjectedCandidate(director, [call("read_scenario", {"ref": "directions"}, "read-route"),
                                                   proposal("金博尔宅", "wrong-position")], database)
        reviewer = CapturedModel(settings.review, ledger, args.output, key+":review")
        harness = assemble_harness(database.work, settings, director_model=director, review_model=reviewer,
            narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
            director_semantic_version=28, mount_runtime_knowledge=False, mount_memory=False,
            mount_knowledge_sharing=False, direct_investigator_value=True)
        result = {"case": key, "expected": expected}
        try:
            run = harness.reviewed_director.run(execution)
            actual = database.data["states"][(room, "character", actor)].payload["current"]["location_id"]
            result.update(status=run.status, game_status=run.status, actual=actual, position_matches=actual==expected)
            if run.status == "completed":
                finish_output(database.work, room, turn.turn_id, owner)
                following = TurnService(database.work).submit(owner, room, actor, PlayerCommand(
                    command_id="scene-follow-"+key, expected_state_version=2, message="我先观察所在位置。"))
                claim = jobs.claim(room, job_id(room, following.turn_id, "director"), worker_id="scene-follow", ttl_seconds=900)
                frame = SummaryContextManager(database.work, budget=ContextBudget(max_context_chars=64000,
                    max_source_chars=20000)).build(claim, include_scene_connections=True)
                result["next_first_refs"] = [q["excerpt_id"] for q in frame.data["original_material_not_history"]]
            saved = {table: {str(k): v.model_dump(mode="json") if hasattr(v, "model_dump") else str(v)
                            for k, v in database.data[table].items()}
                     for table in ("states", "turns", "events", "outbox")}
            (args.output/(key+".game.json")).write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        except Exception as error:
            result.update(status="exception", error_type=type(error).__name__)
        result["provider_calls"] = len(ledger["calls"]) - start
        ledger["cases"].append(result)
        reviewer.save()
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
