"""One natural player line, two locations and deterministic public-roll branches."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES, ModeBudget
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.opening import OpeningSpec
from src_test.domain.game.room_state import CharacterSheet, Vitals
from src_test.infrastructure.content.kimball_opening import load_kimball_rules
from tests.check_fixtures import SequenceRandom
from tests.fakes_runtime import MemoryDatabase
from tests.opening_fixtures import NewOpeningRoom
from tests.settlement_fixtures import revision
from tests.test_kimball_opening import facts

from .confirmation_cache import SAMPLE_LIMIT, MeasuredReads
from .runner import evaluation_mode_settings, run_journey


ROOT = Path(__file__).resolve().parents[2]
ACTION = "我蹲下来看看地上有没有脚印。"
PHASE = "phase_focused_inquiry"
TOMBSTONE = "location_tombstone"
CASES = {
    "cemetery": ("location_cemetery", "confirm", (2, 2)),
    "tombstone_success": (TOMBSTONE, "confirm", (2, 2)),
    "tombstone_failure": (TOMBSTONE, "confirm", (2, 8)),
    "tombstone_cancel": (TOMBSTONE, "cancel", ()),
}


def prepare_room(factory, *, bundle, location):
    def opening(room):
        return OpeningSpec(
            title="单回合评估起点", scenario_id=bundle.definition.scenario_id,
            scenario_version=bundle.definition.version, bundle_hash=bundle.bundle_hash,
            phase_id="phase_open_inquiry", rationale="受信操作者设置两个隔离调查起点。",
            source_refs=("ex_main_start",),
            world={"location_ids": ("location_cemetery", TOMBSTONE, "location_mausoleum")},
            characters=({"character_id": room.character, "controller_user_id": room.player.user_id,
                         "location_id": location, "source_id": "turn-eval-sheet", "sheet": CharacterSheet(
                             name="调查员", attributes={"intelligence": 60},
                             skills={"spot_hidden": 55, "track": 55},
                             vitals=Vitals(hit_points=10, magic_points=10, sanity=50, luck=60))},),
        )

    room = NewOpeningRoom(factory, bundle=bundle, spec_factory=opening)
    try:
        room.prepare()
        if room.initialize().status_code != 200:
            raise RuntimeError("authorized fixture opening was rejected")
        # Advance through the confirmed predecessor using the existing isolated settlement fixture.
        arrival = "调查员已走到那块墓碑旁。" if location == TOMBSTONE else "调查员到了墓地入口。"
        facts(room, "fixture-arrival", {"kind": "record_occurrence", "value": {
            "event_id": "fixture-arrival", "category": "observation", "description": arrival,
            "entity_ids": [location], "evidence": [{"kind": "source_excerpt", "id": "ex_main_focus"}]}},
            revision("fixture-focus", PHASE, "fixture-arrival"))
    except Exception:
        room.client.close()
        raise
    return room


def run_case(case_id, bundle, settings, build_models, *, save, budget_multiplier=1):
    location, decision, dice = CASES[case_id]
    rng = SequenceRandom(*dice)
    db = MemoryDatabase()

    def harness_builder(*args, **kwargs):
        harness = assemble_harness(*args, **kwargs)
        harness.reviewed_director.director.actions.checks.random_below = rng
        return harness

    result = run_journey(db.work, settings, {"id": case_id, "actions": ["inspect"]}, build_models,
        save=save, director_semantic_version=17, capture_timings=True, confirmation_decision=decision,
        confirmation_limit=1, action_messages={"inspect": ACTION},
        room_builder=partial(prepare_room, bundle=bundle, location=location), harness_builder=harness_builder,
        expected_bundle_hash=bundle.bundle_hash, expected_phase=PHASE, budget_multiplier=budget_multiplier)
    return {**result, "random_draws": rng.calls}


def observe(settings, bundle, case_id, mode, directory, budget, *, play=run_case, budget_multiplier=1):
    name = f"{mode}_{case_id}"
    local_budget = ModeBudget(name, budget, SAMPLE_LIMIT * budget_multiplier)
    director = MeasuredReads(settings.director, name + "_director", local_budget,
                             capture_path=directory / f"{name}_director.json")
    reviewer = MeasuredReads(settings.review, name + "_review", local_budget,
                             capture_path=directory / f"{name}_semantic_review.json")
    result = {"case": case_id, "mode": mode, "sample_id": name}

    def save(key, capture):
        if "summary" in capture:
            capture = {**capture, "call_reservations": sorted(
                row["reservation"] for model in (director, reviewer) for row in model.calls)}
        write_json(directory / f"{name}_{key}.json", capture)

    try:
        result["result"] = play(case_id, bundle, settings,
                                    lambda *_: (director, reviewer, reviewer, reviewer), save=save,
                                    budget_multiplier=budget_multiplier)
    except Exception as error:
        result["error_type"] = type(error).__name__
    finally:
        director.client.close()
        reviewer.client.close()
    result["director_calls"] = director.calls
    result["review_calls"] = reviewer.calls
    result["reads"] = {"director": dict(director.reads), "review": dict(reviewer.reads)}
    result["repeat_reads"] = {"director": dict(director.repeat_reads), "review": dict(reviewer.repeat_reads)}
    write_json(directory / f"{name}.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--budget-multiplier", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    selected = {key: CASES[key] for key in (args.case or CASES)}
    modes = (args.mode,) if args.mode else MODES
    planned = len(selected) * len(modes)
    multiplier = args.budget_multiplier
    if not args.execute:
        print(json.dumps({"cases": list(selected), "modes": modes,
                          "planned_turns": planned, "external_call_limit": planned * SAMPLE_LIMIT * multiplier}))
        return
    if not re.fullmatch(r"d006_natural_tracks_[a-z0-9_]{1,36}", args.run_id or ""):
        parser.error("use a new d006_natural_tracks_ run ID")
    base = load_settings()
    settings = {mode: evaluation_mode_settings(base, mode, budget_multiplier=multiplier) for mode in modes}
    for config in settings.values():
        for model in (config.director, config.review):
            model.require_connection()
            url = urlsplit(model.base_url)
            if model.model != "deepseek-flash" or url.scheme != "https" or url.netloc != "api.deepseek.com":
                raise ValueError("this evaluation requires DeepSeek Flash on the official API")
    bundle, _ = load_kimball_rules(ROOT)
    directory = PRIVATE_ROOT / args.run_id
    directory.mkdir(parents=True, exist_ok=False)
    budget = CallBudget(planned * SAMPLE_LIMIT * multiplier, directory / "reservations.jsonl",
                        timeout_seconds=900 * multiplier)
    manifest = {"status": "running", "director_semantic_version": 17, "bundle_hash": bundle.bundle_hash,
                "scenario_version": bundle.definition.version, "cases": selected, "modes": modes, "samples": [],
                "budget_multiplier": multiplier, "per_case_limit": SAMPLE_LIMIT * multiplier}
    write_json(directory / "manifest.json", manifest)

    def run_mode(mode):
        return [observe(settings[mode], bundle, case, mode, directory, budget, budget_multiplier=multiplier)
                for case in selected]

    with ThreadPoolExecutor(max_workers=len(modes)) as workers:
        for samples in workers.map(run_mode, modes):
            manifest["samples"].extend(samples)
            write_json(directory / "manifest.json", manifest)
    manifest.update(status="observed", external_precharges=budget.reserved)
    write_json(directory / "manifest.json", manifest)
    print(json.dumps({"planned_turns": planned, "external_precharges": budget.reserved}))


if __name__ == "__main__":
    main()
