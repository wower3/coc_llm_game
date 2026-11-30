"""Isolated single-turn coverage using natural player inputs and bound fixtures."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
import re
from urllib.parse import urlsplit

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES
from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import load_settings
from src_test.domain.game.capabilities import GameplayOpening
from src_test.domain.scenario.preparation import digest
from src_test.infrastructure.content.kimball_opening import load_kimball_rules
from tests.check_fixtures import SequenceRandom
from tests.fakes_runtime import MemoryDatabase
from tests.memory_fixtures import approved_slice
from tests.opening_fixtures import NewOpeningRoom
from tests.test_confirmed_rolls import test_bundle as protocol_hidden_bundle
from tests.test_encounter_rules import configure as configure_combat
from tests.test_kimball_opening import facts

from . import natural_tracks
from .confirmation_cache import SAMPLE_LIMIT
from .runner import evaluation_mode_settings, run_journey


GREETING = "我走近那个园艺工，跟他打个招呼。"
WAIT = "我在这儿等五分钟。"
CASES = {
    "survey": "我先站在入口环顾一下。",
    "question": "我走近那个园艺工，问他在这儿干了多久。",
    "identity_guess": "那个园艺工该不会就是失踪的金博尔吧？",
    "wait": WAIT,
    "wait_expiry": WAIT,
    "greeting_public": GREETING,
    "greeting_hidden": GREETING,
    "combat_damage": "我冲上去挥拳打那个园艺工。",
    "cold_resume": natural_tracks.ACTION,
}


def hidden_fixture():
    bundle = protocol_hidden_bundle()
    raw = bundle.definition.model_dump(mode="json")
    raw["hidden_checks"][0].update(
        trigger="调查员本轮走近园艺工并主动向他打招呼时触发一次。",
        purpose="主持侧判断园艺工是否表现得愿意继续交谈。只用已绑定的计划。",
        player_view="只能从园艺工的语气、表情或是否回应表现态度。")
    definition = type(bundle.definition).model_validate(raw)
    confirmation = bundle.confirmation.model_copy(update={
        "package_content_sha256": digest(definition.model_dump(mode="json"))})
    return type(bundle)(definition=definition, confirmation=confirmation, sources=bundle.sources)


def prepare_room(factory, *, bundle, case):
    room = NewOpeningRoom(factory, bundle=bundle)
    try:
        actor = room.spec.characters[0]
        sheet = actor.sheet.model_copy(update={"skills": {"spot_hidden": 55, "track": 55, "charm": 55,
                                                            "persuade": 55, "psychology": 55},
                                               "attributes": {"intelligence": 60}})
        npc = room.spec.npcs[0]
        room.spec = room.spec.model_copy(update={"characters": (actor.model_copy(update={"sheet": sheet}),),
            "npcs": (npc.model_copy(update={"value": npc.value.model_copy(update={
                "name": "梅洛迪亚斯·杰弗逊", "keeper_notes": ()})}),)})
        if case == "combat_damage":
            configure_combat(room)
        if case == "wait_expiry":
            gameplay = GameplayOpening(clock={"start_minute": 1078, "night_start": 1080, "night_end": 360})
            room.spec = room.spec.model_copy(update={"gameplay": gameplay})
        room.prepare()
        if room.initialize().status_code != 200:
            raise RuntimeError("isolated fixture opening was rejected")
        if case == "wait_expiry":
            facts(room, "fixture-dust", {"kind": "record_occurrence", "value": {
                "event_id": "fixture-dust", "category": "observation",
                "description": "一阵风把尘土吹进调查员眼睛。他打算停留等刺痛，估计约三分钟会缓解。",
                "evidence": [{"kind": "source_excerpt", "id": "ex_arrival"}]}}, {
                "kind": "set_condition", "subject": {"kind": "character", "id": room.character},
                "condition": "eye_irritation", "expected_present": False, "present": True, "until_elapsed": 3,
                "evidence": [{"kind": "game_event", "id": "fixture-dust"}]})
    except Exception:
        room.client.close()
        raise
    return room


def play(case, bundle, settings, build_models, *, save, budget_multiplier=1):
    db = MemoryDatabase()
    fixed = {"greeting_hidden": (1, 2), "combat_damage": (2, 1, 0, 7, 2), "cold_resume": (2, 2)}
    rng = SequenceRandom(*fixed[case]) if case in fixed else None
    cold = case == "cold_resume"
    builder = (partial(natural_tracks.prepare_room, bundle=bundle, location=natural_tracks.TOMBSTONE) if cold
               else partial(prepare_room, bundle=bundle, case=case))

    def harness_builder(*args, **kwargs):
        harness = assemble_harness(*args, **kwargs)
        if rng is not None:
            harness.reviewed_director.director.actions.checks.random_below = rng
        return harness

    result = run_journey(db.work, settings, {"id": case, "actions": ["inspect"]}, build_models,
        save=save, director_semantic_version=17, capture_timings=True, confirmation_decision="confirm",
        confirmation_limit=2 if case == "combat_damage" else 1, action_messages={"inspect": CASES[case]},
        room_builder=builder, harness_builder=harness_builder, expected_bundle_hash=bundle.bundle_hash,
        expected_phase=natural_tracks.PHASE if cold else "phase_cemetery_visit", reuse_confirmation_prefix=not cold,
        budget_multiplier=budget_multiplier)
    return {**result, "random_draws": rng.calls if rng is not None else None,
            "checks": [{"kind": row.request.plan.kind, "hidden": row.request.hidden, "value": row.outcome.value,
                        "related_rolls": {key: value.value for key, value in (row.outcome.related_rolls or {}).items()},
                        "applied": row.applied_state_version is not None} for row in db.data["checks"].values()]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--run-id")
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--budget-multiplier", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    selected = tuple(dict.fromkeys(args.case or CASES))
    modes = (args.mode,) if args.mode else MODES
    planned = len(selected) * len(modes)
    multiplier = args.budget_multiplier
    if not args.execute:
        print(json.dumps({"cases": selected, "modes": modes, "planned_turns": planned,
                          "external_call_limit": planned * SAMPLE_LIMIT * multiplier}))
        return
    if not re.fullmatch(r"d006_single_turn_[a-z0-9_]{1,36}", args.run_id or ""):
        parser.error("use a new d006_single_turn_ run ID")
    base = load_settings()
    settings = {mode: evaluation_mode_settings(base, mode, budget_multiplier=multiplier) for mode in modes}
    for config in settings.values():
        for model in (config.director, config.review):
            model.require_connection()
            url = urlsplit(model.base_url)
            if model.model != "deepseek-flash" or url.scheme != "https" or url.netloc != "api.deepseek.com":
                raise ValueError("this evaluation requires DeepSeek Flash on the official API")
    guardian = approved_slice()
    bundles = {"greeting_hidden": hidden_fixture(), "cold_resume": load_kimball_rules(natural_tracks.ROOT)[0]}
    directory = PRIVATE_ROOT / args.run_id
    directory.mkdir(parents=True, exist_ok=False)
    budget = CallBudget(planned * SAMPLE_LIMIT * multiplier, directory / "reservations.jsonl",
                        timeout_seconds=1800 * multiplier)
    manifest = {"status": "running", "director_semantic_version": 17, "cases": selected, "modes": modes,
                "budget_multiplier": multiplier, "per_case_limit": SAMPLE_LIMIT * multiplier,
                "bundle_hashes": {case: bundles.get(case, guardian).bundle_hash for case in selected}, "samples": []}
    write_json(directory / "manifest.json", manifest)

    def run_case_mode(pair):
        case, mode = pair
        return natural_tracks.observe(settings[mode], bundles.get(case, guardian), case, mode, directory, budget,
                                      play=play, budget_multiplier=multiplier)

    with ThreadPoolExecutor(max_workers=3) as workers:
        for sample in workers.map(run_case_mode, ((case, mode) for case in selected for mode in modes)):
            manifest["samples"].append(sample)
            write_json(directory / "manifest.json", manifest)
    manifest.update(status="observed", external_precharges=budget.reserved)
    write_json(directory / "manifest.json", manifest)
    print(json.dumps({"planned_turns": planned, "external_precharges": budget.reserved}))


if __name__ == "__main__":
    main()
