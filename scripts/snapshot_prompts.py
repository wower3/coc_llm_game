"""Freeze what the harness actually shows each model, so a refactor can be proven text-identical.

Walks every harness version through the same composition path production uses
(`assemble_harness`), then records the prompt text, the tool specs and the four profile
hashes for all three sides: director, semantic reviewer, scene-condition agent.

Three modes:

    --baseline PATH   read-only fingerprint table (one line per version; diff after a change)
    --write DIR       materialise `assembled/v<N>/` from the live composition path
    --verify DIR      compare an existing snapshot tree against the live composition path

What a snapshot may and may not claim:

    prompt.md / tools.json   are *data*: they are what the model is fed, byte for byte.
    *_sha256                 are *integrity*: recomputed from those files on load.
    prompt_hash and friends  are *identity*: recorded facts, NOT derivable from the files.

The last point is easy to get wrong. `tools_hash` is built by chaining, e.g. v29 mixes in
the previous tools_hash and the extra tool groups that are only exposed conditionally, and
v31+ mixes in the whole skill package text. Two versions can therefore show identical text
to the model and still own different hashes. So the loader records these hashes instead of
recomputing them, and the snapshot test only proves "these files are the files whose hash
was this".
"""

import argparse
import hashlib
import json
import os
import sys
from unittest.mock import patch

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from tests.director_fixtures import ScriptedDirectorModel  # noqa: E402  (controlled stub, never calls a model)
from tests.fakes_runtime import MemoryDatabase  # noqa: E402
from src_test.adapter.runtime_services import assemble_harness  # noqa: E402
from src_test.config.settings import DatabaseSettings, ModelSettings, Settings  # noqa: E402
from src_test.domain.scenario.preparation import digest  # noqa: E402
from src_test.service.harness import versions  # noqa: E402

SCHEMA = "harness-prompt-baseline-1"

# Newest version the launcher accepts, read from the single version table so a
# new version cannot be added to one place and forgotten in another.
MAX_VERSION = versions.CURRENT_DIRECTOR_VERSION


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha_json(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def director_record(director):
    return {
        "prompt_chars": len(director.prompt),
        "prompt_sha256": sha(director.prompt),
        "context_chars": len(director.context_prompt),
        "context_sha256": sha(director.context_prompt),
        "tools_count": len(director.tools),
        "tools_sha256": sha_json(list(director.tools)),
        "prompt_hash": director.profile.prompt_hash,
        "tools_hash": director.profile.tools_hash,
        "schema_hash": director.profile.schema_hash,
        "configuration_hash": director.profile.configuration_hash,
    }


def review_record(reviewer):
    return {
        "prompt_chars": len(reviewer.prompt),
        "prompt_sha256": sha(reviewer.prompt),
        "tools_count": len(reviewer.tools),
        "tools_sha256": sha_json(list(reviewer.tools)),
        "prompt_hash": reviewer.profile.prompt_hash,
        "tools_hash": reviewer.profile.tools_hash,
        "schema_hash": reviewer.profile.schema_hash,
        "configuration_hash": reviewer.profile.configuration_hash,
    }


def condition_record(agent):
    return {
        "prompt_chars": len(agent.prompt),
        "prompt_sha256": sha(agent.prompt),
        "legacy_prompt_sha256": sha(agent.legacy_prompt),
        "path_prompt_sha256": sha(agent.path_prompt),
        "profile": agent.profile,
        "legacy_profile": agent.legacy_profile,
        "path_profile": agent.path_profile,
    }


SNAPSHOT_SCHEMA = "harness-prompt-snapshot-1"
SNAPSHOT_ROOT = os.path.join(REPO, "src_test", "service", "harness", "assembled")

# The skill packages are a live model input: they are not inside tools.json, they are served
# on demand through the `skill` / `read_skill_reference` tools, straight from the dict the
# runner holds. Freezing them is what makes the snapshot the whole input, and it also turns
# the identity hashes of the current generation from "recorded" into "recomputable":
#
#     prompt_hash = digest([prompt, skills, tag])      tools_hash = digest([tools, skills])
#
# That holds for v31-v35 with the tags below. Older versions chain their hashes through
# earlier versions and cannot be recomputed — their hashes stay recorded facts. This table is
# a historical record: adding a version that follows the rule means adding its tag here.
DERIVABLE_TAGS = {
    31: "scene-director-31",
    32: "scene-director-31",
    33: "scene-director-routes-33",
    34: "scene-director-visited-routes-34",
    35: "scene-director-user-routes-35",
}

IDENTITY_NOTE = (
    "prompt_hash / tools_hash / schema_hash / configuration_hash 是当时的身份记录。"
    "prompt_hash_tag 非空时（v31+），prompt_hash 与 tools_hash 可由本目录文件重算："
    "digest([prompt, skills, tag]) 与 digest([tools, skills])；更早的版本哈希链式吸收上一版，"
    "无法重算，只作记录。文件负责喂模型，*_sha256 负责证明文件没被改过。"
)


def probe(version):
    """Compose one version exactly as the runtime does, with a stub model that never runs.

    Returns (record, raw): `record` is the fingerprint table written to the baseline,
    `raw` is the text/tool data a snapshot directory stores.
    """
    model_settings = ModelSettings("test-only", "", "https://unused.invalid", 0.1, 0.1)
    settings = Settings(director=model_settings, summary=model_settings,
                        database=DatabaseSettings("", 3306, "", "", ""), max_model_calls=48, max_revisions=16)
    database = MemoryDatabase()
    # Compare against the independent generator, never against the files being verified.
    with patch.dict(os.environ, {"HARNESS_PROMPT_SOURCE": "code"}):
        harness = assemble_harness(
            database.work, settings,
            director_model=ScriptedDirectorModel([]), review_model=ScriptedDirectorModel([]),
            narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
            condition_model=ScriptedDirectorModel([]), director_semantic_version=version)
    reviewed = harness.reviewed_director
    director, reviewer, condition = reviewed.director, reviewed.reviewer, reviewed.condition_agent
    narrator = harness.narrator
    raw = {
        "director_prompt": director.prompt,
        "director_context": director.context_prompt,
        "director_tools": list(director.tools),
        "director_skills": dict(director.skill_packages or {}),
        # The critical-progress-check skill body: appended to the prompt *and* served by
        # `load_skill` at runtime, so it is both text and behaviour. Freezing only the prompt would
        # leave the tool answering with nothing.
        "director_progress_skill": director.progress_skill,
        "review_prompt": reviewer.prompt,
        "review_tools": list(reviewer.tools),
        # The reviewer validates the model's reply against this JSON schema, so it decides whether a
        # reply is accepted. It is not prompt text and a reader cannot infer it, so it is frozen too.
        "review_schema": reviewer.schema,
        # A second model input that never appears inside `review.prompt` (v18+). Kept out of the
        # fingerprint table so the baseline stays comparable, but it has to be frozen or a frozen
        # version would still read live text from prompts/.
        "review_fact_summary": getattr(reviewer, "fact_summary_prompt", None),
        "condition_prompt": condition.prompt if condition else None,
        "condition_legacy": condition.legacy_prompt if condition else None,
        "condition_path": condition.path_prompt if condition else None,
        "narration_context": narrator.contexts.prompt,
        "narration_review": narrator.review_prompt,
    }
    record = {
        "review_version": reviewer.semantic_version,
        "director": director_record(director),
        "review": review_record(reviewer),
        "scene_condition": condition_record(condition) if condition else None,
        # Narration has no version ladder; it is recorded per version only so a difference shows up.
        "narration": {
            "context_chars": len(narrator.contexts.prompt),
            "context_sha256": sha(narrator.contexts.prompt),
            "review_chars": len(narrator.review_prompt),
            "review_sha256": sha(narrator.review_prompt),
        },
    }
    return record, raw


def build(version):
    return probe(version)[0]


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_json(path, value):
    _write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def write_snapshot(version, record, raw, root=SNAPSHOT_ROOT):
    """Materialise one version directory. Deterministic: same input, same bytes, no timestamps."""
    directory = os.path.join(root, f"v{version}")
    os.makedirs(directory, exist_ok=True)
    manifest = {
        "schema": SNAPSHOT_SCHEMA,
        "version": version,
        "review_version": record["review_version"],
        "note": IDENTITY_NOTE,
        "director": {
            "prompt_file": "director.prompt.md",
            "prompt_chars": record["director"]["prompt_chars"],
            "prompt_sha256": record["director"]["prompt_sha256"],
            "context_file": "director.context.md",
            "context_chars": record["director"]["context_chars"],
            "context_sha256": record["director"]["context_sha256"],
            "tools_file": "director.tools.json",
            "tools_count": record["director"]["tools_count"],
            "tools_sha256": record["director"]["tools_sha256"],
            "skills_file": "director.skills.json",
            "skills_count": len(raw["director_skills"]),
            "skills_sha256": sha_json(raw["director_skills"]),
            **({} if raw["director_progress_skill"] is None else {
                "progress_skill_file": "director.progress_skill.md",
                "progress_skill_chars": len(raw["director_progress_skill"]),
                "progress_skill_sha256": sha(raw["director_progress_skill"]),
            }),
            "prompt_hash_tag": DERIVABLE_TAGS.get(version),
            "prompt_hash": record["director"]["prompt_hash"],
            "tools_hash": record["director"]["tools_hash"],
            "schema_hash": record["director"]["schema_hash"],
            "configuration_hash": record["director"]["configuration_hash"],
        },
        "review": {
            "prompt_file": "review.prompt.md",
            "prompt_chars": record["review"]["prompt_chars"],
            "prompt_sha256": record["review"]["prompt_sha256"],
            "tools_file": "review.tools.json",
            "tools_count": record["review"]["tools_count"],
            "tools_sha256": record["review"]["tools_sha256"],
            "schema_file": "review.schema.json",
            "schema_sha256": sha_json(raw["review_schema"]),
            "prompt_hash": record["review"]["prompt_hash"],
            "tools_hash": record["review"]["tools_hash"],
            "schema_hash": record["review"]["schema_hash"],
            "configuration_hash": record["review"]["configuration_hash"],
            **({} if raw["review_fact_summary"] is None else {
                "fact_summary_file": "review.fact_summary.md",
                "fact_summary_chars": len(raw["review_fact_summary"]),
                "fact_summary_sha256": sha(raw["review_fact_summary"]),
            }),
        },
        "scene_condition": None,
        "narration": record["narration"],
    }
    _write_text(os.path.join(directory, "director.prompt.md"), raw["director_prompt"])
    _write_text(os.path.join(directory, "director.context.md"), raw["director_context"])
    _write_json(os.path.join(directory, "director.tools.json"), raw["director_tools"])
    _write_json(os.path.join(directory, "director.skills.json"), raw["director_skills"])
    if raw["director_progress_skill"] is not None:
        _write_text(os.path.join(directory, "director.progress_skill.md"), raw["director_progress_skill"])
    _write_text(os.path.join(directory, "review.prompt.md"), raw["review_prompt"])
    if raw["review_fact_summary"] is not None:
        _write_text(os.path.join(directory, "review.fact_summary.md"), raw["review_fact_summary"])
    _write_json(os.path.join(directory, "review.tools.json"), raw["review_tools"])
    _write_json(os.path.join(directory, "review.schema.json"), raw["review_schema"])
    if record["scene_condition"]:
        condition = record["scene_condition"]
        _write_text(os.path.join(directory, "condition.prompt.md"), raw["condition_prompt"])
        _write_text(os.path.join(directory, "condition.legacy.md"), raw["condition_legacy"])
        _write_text(os.path.join(directory, "condition.path.md"), raw["condition_path"])
        manifest["scene_condition"] = {
            "prompt_file": "condition.prompt.md",
            "prompt_chars": condition["prompt_chars"],
            "prompt_sha256": condition["prompt_sha256"],
            "legacy_file": "condition.legacy.md",
            "legacy_prompt_sha256": condition["legacy_prompt_sha256"],
            "path_file": "condition.path.md",
            "path_prompt_sha256": condition["path_prompt_sha256"],
            "profile": condition["profile"],
            "legacy_profile": condition["legacy_profile"],
            "path_profile": condition["path_profile"],
        }
    _write_json(os.path.join(directory, "manifest.json"), manifest)
    return directory


def _read_text(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def verify_snapshot(version, record, raw, root=SNAPSHOT_ROOT):
    """Return a list of disagreements between an existing directory and the live composition."""
    directory = os.path.join(root, f"v{version}")
    problems = []
    if not os.path.isdir(directory):
        return [f"v{version}: 目录不存在"]
    manifest_path = os.path.join(directory, "manifest.json")
    if not os.path.isfile(manifest_path):
        return [f"v{version}: 缺 manifest.json"]
    manifest = json.loads(_read_text(manifest_path))
    expected = {
        "director.prompt.md": raw["director_prompt"],
        "director.context.md": raw["director_context"],
        "review.prompt.md": raw["review_prompt"],
    }
    if record["scene_condition"]:
        expected["condition.prompt.md"] = raw["condition_prompt"]
        expected["condition.legacy.md"] = raw["condition_legacy"]
        expected["condition.path.md"] = raw["condition_path"]
    if raw["review_fact_summary"] is not None:
        expected["review.fact_summary.md"] = raw["review_fact_summary"]
    if raw["director_progress_skill"] is not None:
        expected["director.progress_skill.md"] = raw["director_progress_skill"]
    for name, text in expected.items():
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            problems.append(f"v{version}: 缺 {name}")
        elif _read_text(path) != text:
            problems.append(f"v{version}: {name} 与实时装配不一致")
    for name, value in (("director.tools.json", raw["director_tools"]), ("review.tools.json", raw["review_tools"]),
                        ("director.skills.json", raw["director_skills"]),
                        ("review.schema.json", raw["review_schema"])):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            problems.append(f"v{version}: 缺 {name}")
        elif json.loads(_read_text(path)) != value:
            problems.append(f"v{version}: {name} 与实时装配不一致")
    for side in ("director", "review"):
        for key in ("prompt_hash", "tools_hash", "schema_hash", "configuration_hash"):
            if manifest.get(side, {}).get(key) != record[side][key]:
                problems.append(f"v{version}: {side}.{key} 与实时装配不一致")
    tag = manifest.get("director", {}).get("prompt_hash_tag")
    if tag:
        recomputed = digest([raw["director_prompt"], raw["director_skills"], tag])
        if recomputed != manifest["director"]["prompt_hash"]:
            problems.append(f"v{version}: prompt_hash 无法由文件重算")
        if digest([raw["director_tools"], raw["director_skills"]]) != manifest["director"]["tools_hash"]:
            problems.append(f"v{version}: tools_hash 无法由文件重算")
    if record["scene_condition"]:
        for key in ("profile", "legacy_profile", "path_profile"):
            if manifest.get("scene_condition", {}).get(key) != record["scene_condition"][key]:
                problems.append(f"v{version}: scene_condition.{key} 与实时装配不一致")
    return problems


def main():
    parser = argparse.ArgumentParser(description="Record or materialise harness prompt/tool fingerprints per version.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--baseline", help="write the fingerprint JSON to this path")
    group.add_argument("--write", help="materialise snapshot directories under this root")
    group.add_argument("--verify", help="compare an existing snapshot root against the live composition")
    parser.add_argument("--versions", default=None, help="comma separated subset, e.g. 34,35")
    args = parser.parse_args()

    versions = ([int(v) for v in args.versions.split(",")] if args.versions
                else list(range(0, MAX_VERSION + 1)))

    if args.write or args.verify:
        root = os.path.abspath(args.write or args.verify)
        problems = []
        for version in versions:
            record, raw = probe(version)
            if args.write:
                write_snapshot(version, record, raw, root=root)
                print(f"v{version:<3} 写入 {os.path.relpath(os.path.join(root, f'v{version}'), REPO)}", flush=True)
            else:
                found = verify_snapshot(version, record, raw, root=root)
                problems.extend(found)
                print(f"v{version:<3} {'OK' if not found else '不一致'}", flush=True)
        if args.verify:
            if problems:
                print("\n不一致明细：")
                for line in problems:
                    print("  -", line)
                raise SystemExit(1)
            print(f"\n{len(versions)} 版全部与实时装配一致")
        return

    result = {
        "schema": SCHEMA,
        "note": "由 scripts/snapshot_prompts.py 生成；装配方式改动后须重跑并逐项比对，"
                "任何一版指纹变化都要能解释。",
        "current_version": MAX_VERSION,
        "versions": {},
    }
    for version in versions:
        record = build(version)
        result["versions"][str(version)] = record
        print(f"v{version:<3} director={record['director']['prompt_chars']:>5}字 "
              f"review={record['review']['prompt_chars']:>5}字(v{record['review_version']}) "
              f"condition={'yes' if record['scene_condition'] else 'no'}", flush=True)

    directory = os.path.dirname(os.path.abspath(args.baseline))
    os.makedirs(directory, exist_ok=True)
    with open(args.baseline, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"写入 {args.baseline}（{len(result['versions'])} 版）")


if __name__ == "__main__":
    # Only the CLI pins the working directory; importing this module (tests do) must not.
    os.chdir(REPO)
    main()
