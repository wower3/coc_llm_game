"""Run the same registered CoC trajectory under both DeepSeek thinking policies."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from evals.progress_alignment.runner import CallBudget, PRIVATE_ROOT, write_json
from evals.reply_modes.runner import MODES, ModeBudget
from evals.vertical_slice.runner import CapturedModel, ROLES
from src_test.config.settings import load_settings
from src_test.domain.scenario.preparation import digest
from tests.fakes_runtime import MemoryDatabase

from .runner import (
    DIRECTOR_MAX_MODEL_CALLS, DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS, REGISTRY,
    evaluation_mode_settings, registry, run_journey,
)

# 这套比较评估的预期结果是在 v9 上取的证（V-385）。切到当前版要重新取证，
# 所以这里钉住基线，而不是跟着 CURRENT_DIRECTOR_VERSION 漂移。
EVAL_BASELINE_VERSION = 9


DEFAULT_TRAJECTORY = "question_then_survey"


def comparison_plan(trajectory=DEFAULT_TRAJECTORY, turns=1, decision="cancel"):
    frozen = registry()
    case = next((item for item in frozen["trajectories"] if item["id"] == trajectory), None)
    if case is None or not 1 <= turns <= len(case["actions"]) or decision not in ("confirm", "cancel"):
        raise ValueError("select a registered trajectory and a valid number of turns")
    per_mode = min(12 * turns, frozen["per_journey_call_limit"])
    return {
        "suite_version": "d006-thinking-comparison-2",
        "registry_hash": digest(frozen),
        "case": {**case, "actions": case["actions"][:turns]},
        "modes": list(MODES),
        "per_mode_call_limit": per_mode,
        "global_call_limit": per_mode * len(MODES),
        "timeout_seconds": frozen["timeout_seconds"],
        "director_semantic_version": EVAL_BASELINE_VERSION,
        "director_max_model_calls": DIRECTOR_MAX_MODEL_CALLS,
        "director_review_max_output_tokens": DIRECTOR_REVIEW_MAX_OUTPUT_TOKENS,
        "test_client_decision": decision,
        "test_client_confirmation_limit_per_turn": 4,
    }


def model_metrics(rows):
    elapsed = [row["elapsed_seconds"] for row in rows if "elapsed_seconds" in row]
    result = {
        "calls": len(rows),
        "timed_calls": len(elapsed),
        "first_call_seconds": rows[0].get("elapsed_seconds") if rows else None,
        "total_seconds": round(sum(elapsed), 3),
        "mean_seconds": round(sum(elapsed) / len(elapsed), 3) if elapsed else None,
    }
    for field in ("input_tokens", "output_tokens", "reasoning_tokens"):
        counts = [(row.get("reply") or row.get("error_diagnostics", {})).get(field) for row in rows]
        observed = [count for count in counts if count is not None]
        result[field] = {"total": sum(observed) if observed else None, "measured_calls": len(observed)}
    return result


def run_comparison(settings, run_id, *, trajectory=DEFAULT_TRAJECTORY, turns=1, decision="cancel",
                   private_root=PRIVATE_ROOT):
    if not re.fullmatch(r"d006_thinking_[a-z0-9_]{1,45}", run_id):
        raise ValueError("an explicit D-006 thinking comparison run ID is required")
    manifest = comparison_plan(trajectory, turns, decision)
    if settings.narration_render_mode != "approved_source":
        raise ValueError("comparison requires the approved-source delivery path")
    selected = {mode: evaluation_mode_settings(settings, mode) for mode in MODES}
    configurations = {mode: (config.director, config.review, config.narration, config.review)
                      for mode, config in selected.items()}
    for configs in configurations.values():
        for config in configs:
            config.require_connection()
            if config.model != "deepseek-flash":
                raise ValueError("this comparison is defined for deepseek-flash")

    directory = Path(private_root) / run_id
    directory.mkdir(parents=True, exist_ok=False)
    budget = CallBudget(manifest["global_call_limit"], directory / "reservations.jsonl",
                        timeout_seconds=manifest["timeout_seconds"])
    root = REGISTRY.resolve().parents[2]
    sources = set((root / "src_test").rglob("*.py"))
    sources.update((root / "src_test/service/harness/prompts").glob("*.md"))
    sources.update((root / "src_test/service/harness/skills").rglob("*.md"))
    sources.update((root / "src_test/service/harness/skills_v10").rglob("*.md"))
    sources.update((root / "src_test/service/harness/skills_v11").rglob("*.md"))
    sources.update(root / name for name in (
        "evals/investigation_orders/comparison.py", "evals/investigation_orders/runner.py",
        "evals/investigation_orders/cases.json", "evals/vertical_slice/runner.py", "evals/reply_modes/runner.py",
        "evals/progress_alignment/runner.py", "tests/fakes_runtime.py", "tests/opening_fixtures.py",
        "tests/room_state_fixtures.py",
    ))
    manifest.update(run_id=run_id, status="running", samples=[], external_precharges=0,
                    mode_precharges=dict.fromkeys(MODES, 0), raw_reasoning_saved=False,
                    actual_human_or_browser_delivery=False, transport="in_process_ASGI_test_consumer",
                    storage="isolated_transactional_memory", semantic_review="pending",
                    source_sha256={p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
                                   for p in sorted(sources)},
                    role_configuration={mode: {role: {"model": config.model,
                        "thinking_mode": config.thinking_mode, **config.thinking_parameters(),
                        "temperature": config.temperature, "timeout_seconds": config.timeout_seconds,
                        "max_output_tokens": config.max_output_tokens, "json_mode": config.json_mode}
                        for role, config in zip(ROLES, configs)} for mode, configs in configurations.items()})
    write_json(directory / "manifest.json", manifest)
    case = manifest["case"]
    for mode, config in selected.items():
        sample_id = f"{mode}_{case['id']}"
        mode_budget = ModeBudget(mode, budget, manifest["per_mode_call_limit"])
        models = []

        def builder(fixture, trajectory):
            models.extend(CapturedModel(item, role, sample_id, directory, mode_budget)
                          for role, item in zip(ROLES, configurations[mode]))
            return tuple(models)

        saved_reservations = {}
        assigned_reservations = set()

        def save(name, value):
            if "summary" in value:
                if name not in saved_reservations:
                    saved_reservations[name] = sorted(
                        row["reservation"] for model in models for row in model.calls
                        if row["reservation"] not in assigned_reservations
                    )
                    assigned_reservations.update(saved_reservations[name])
                value = {**value, "call_reservations": saved_reservations[name]}
            write_json(directory / f"{sample_id}_{name}.json", value)

        sample = {"sample_id": sample_id, "mode": mode}
        try:
            db = MemoryDatabase()
            sample.update(status="observed", result=run_journey(
                db.work, config, case, builder, director_semantic_version=EVAL_BASELINE_VERSION,
                capture_timings=True, confirmation_decision=decision,
                confirmation_limit=manifest["test_client_confirmation_limit_per_turn"],
                save=save,
            ))
        except Exception as error:
            sample.update(status="interrupted", error_type=type(error).__name__)
        sample["role_metrics"] = {model.role: model_metrics(model.calls) for model in models}
        calls = sorted((row for model in models for row in model.calls), key=lambda row: row["reservation"])
        sample["model_metrics"] = model_metrics(calls)
        manifest["samples"].append(sample)
        manifest["mode_precharges"][mode] = mode_budget.reserved
        manifest["external_precharges"] = budget.reserved
        write_json(directory / "manifest.json", manifest)
    manifest["status"] = "observed"
    write_json(directory / "manifest.json", manifest)
    return directory, manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trajectory", default=DEFAULT_TRAJECTORY)
    parser.add_argument("--turns", type=int, default=1)
    parser.add_argument("--decision", choices=("confirm", "cancel"), default="cancel")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps(comparison_plan(args.trajectory, args.turns, args.decision), ensure_ascii=False))
        return 0
    if not args.run_id:
        parser.error("--execute requires --run-id")
    try:
        _, result = run_comparison(load_settings(), args.run_id, trajectory=args.trajectory, turns=args.turns,
                                   decision=args.decision)
    except (ValueError, FileExistsError) as error:
        print(json.dumps({"status": "execution_rejected", "error_type": type(error).__name__}))
        return 1
    print(json.dumps({key: result[key] for key in ("status", "mode_precharges", "samples")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
