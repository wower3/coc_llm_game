"""The frozen per-version prompt snapshots stay true to what the harness composed.

Two different promises are checked here, and it matters that they are different:

* the files are *the* files: their sha256 matches the manifest, and every text/tool blob
  equals what the live composition path produces right now (this second half retires once
  the composition path is deleted — after that only the manifest can speak);
* the recorded hashes are *the* hashes: they equal the baseline table, so a snapshot can
  never quietly drift away from the version it claims to be.

Directory layout (one per version, all files read-only by convention):

    assembled/v<N>/manifest.json        identity hashes + integrity hashes
    assembled/v<N>/director.prompt.md   text fed to the director model
    assembled/v<N>/director.context.md  context prompt (identical across versions today)
    assembled/v<N>/director.tools.json  tool definitions, in order
    assembled/v<N>/review.*             the semantic reviewer side
    assembled/v<N>/condition.*          scene-condition agent (v31+)
"""

import json
import unittest
from hashlib import sha256
from pathlib import Path

from scripts.snapshot_prompts import MAX_VERSION, SNAPSHOT_SCHEMA, probe, verify_snapshot
from src_test.domain.scenario.preparation import digest

ROOT = Path(__file__).resolve().parents[1]
ASSEMBLED = ROOT / "src_test" / "service" / "harness" / "assembled"
BASELINE = ROOT / "tests" / "prompt_baseline.json"

IDENTITY_KEYS = ("prompt_hash", "tools_hash", "schema_hash", "configuration_hash")


def sha(text):
    return sha256(text.encode("utf-8")).hexdigest()


def read_text(path):
    return path.read_text(encoding="utf-8")


def read_json(path):
    return json.loads(read_text(path))


def versions():
    return range(0, MAX_VERSION + 1)


class SnapshotLayoutTests(unittest.TestCase):
    """Cheap structural checks: no model, no composition, just the files on disk."""

    def test_every_version_has_a_directory_and_manifest(self):
        for version in versions():
            directory = ASSEMBLED / f"v{version}"
            self.assertTrue(directory.is_dir(), f"v{version} 缺目录")
            manifest = read_json(directory / "manifest.json")
            self.assertEqual(manifest["schema"], SNAPSHOT_SCHEMA)
            self.assertEqual(manifest["version"], version)
            for side in ("director", "review"):
                for key in ("prompt_sha256", "tools_sha256"):
                    self.assertIn(key, manifest[side], f"v{version} {side} 缺 {key}")

    def test_manifest_text_hashes_match_the_files(self):
        """If someone edits a frozen prompt by hand, this is what notices."""
        for version in versions():
            directory = ASSEMBLED / f"v{version}"
            manifest = read_json(directory / "manifest.json")
            director = manifest["director"]
            self.assertEqual(sha(read_text(directory / director["prompt_file"])), director["prompt_sha256"],
                             f"v{version} 导演 prompt 与 manifest 不符")
            self.assertEqual(sha(read_text(directory / director["context_file"])), director["context_sha256"],
                             f"v{version} 导演 context 与 manifest 不符")
            self.assertEqual(sha(json.dumps(read_json(directory / director["tools_file"]), ensure_ascii=False,
                                             sort_keys=True)),
                             director["tools_sha256"], f"v{version} 导演工具与 manifest 不符")
            review = manifest["review"]
            self.assertEqual(sha(read_text(directory / review["prompt_file"])), review["prompt_sha256"],
                             f"v{version} 审阅 prompt 与 manifest 不符")
            self.assertEqual(sha(json.dumps(read_json(directory / director["skills_file"]), ensure_ascii=False,
                                            sort_keys=True)),
                             director["skills_sha256"], f"v{version} 技能包与 manifest 不符")

    def test_tool_file_matches_the_recorded_count(self):
        for version in versions():
            directory = ASSEMBLED / f"v{version}"
            manifest = read_json(directory / "manifest.json")
            for side in ("director", "review"):
                tools = read_json(directory / manifest[side]["tools_file"])
                self.assertEqual(len(tools), manifest[side]["tools_count"], f"v{version} {side} 工具数不符")
            skills = read_json(directory / manifest["director"]["skills_file"])
            self.assertEqual(len(skills), manifest["director"]["skills_count"], f"v{version} 技能包数不符")

    def test_skills_are_frozen_where_they_exist(self):
        """Skills are a live model input served through the `skill` tool, not part of tools.json."""
        for version in versions():
            manifest = read_json(ASSEMBLED / f"v{version}" / "manifest.json")
            skills = read_json(ASSEMBLED / f"v{version}" / manifest["director"]["skills_file"])
            if version < 9:
                self.assertEqual(skills, {}, f"v{version} 不该有技能包")
            else:
                self.assertGreater(len(skills), 0, f"v{version} 缺技能包")
                for key, package in skills.items():
                    self.assertIn("instructions", package, f"v{version} {key} 缺 instructions")
                    self.assertIn("references", package, f"v{version} {key} 缺 references")

    def test_condition_side_only_exists_where_expected(self):
        for version in versions():
            manifest = read_json(ASSEMBLED / f"v{version}" / "manifest.json")
            directory = ASSEMBLED / f"v{version}"
            if version >= 31:
                self.assertIsNotNone(manifest["scene_condition"], f"v{version} 应带条件侧")
                for name in ("condition.prompt.md", "condition.legacy.md", "condition.path.md"):
                    self.assertTrue((directory / name).is_file(), f"v{version} 缺 {name}")
            else:
                self.assertIsNone(manifest["scene_condition"], f"v{version} 不该带条件侧")
                self.assertFalse((directory / "condition.prompt.md").exists(), f"v{version} 多出条件侧文件")

    def test_narration_is_version_invariant(self):
        """Narration has no version ladder, so one copy would do — the fact is worth locking."""
        shapes = {json.dumps(read_json(ASSEMBLED / f"v{v}" / "manifest.json")["narration"], sort_keys=True)
                  for v in versions()}
        self.assertEqual(len(shapes), 1, "叙述侧出现了版本差异，说明它其实受版本影响")


class SnapshotIdentityTests(unittest.TestCase):
    """The recorded hashes must equal the baseline table — no drift from the version claimed."""

    @classmethod
    def setUpClass(cls):
        cls.baseline = read_json(BASELINE)["versions"]

    def test_identity_hashes_match_the_baseline(self):
        for version in versions():
            manifest = read_json(ASSEMBLED / f"v{version}" / "manifest.json")
            expected = self.baseline[str(version)]
            for side in ("director", "review"):
                for key in IDENTITY_KEYS:
                    self.assertEqual(manifest[side][key], expected[side][key],
                                     f"v{version} {side}.{key} 与基线不符")
            self.assertEqual(manifest["review_version"], expected["review_version"], f"v{version} 审阅版本不符")
            if expected["scene_condition"]:
                for key in ("profile", "legacy_profile", "path_profile", "prompt_sha256"):
                    self.assertEqual(manifest["scene_condition"][key], expected["scene_condition"][key],
                                     f"v{version} 条件侧 {key} 与基线不符")

    def test_text_hashes_match_the_baseline(self):
        for version in versions():
            manifest = read_json(ASSEMBLED / f"v{version}" / "manifest.json")
            expected = self.baseline[str(version)]
            self.assertEqual(manifest["director"]["prompt_sha256"], expected["director"]["prompt_sha256"])
            self.assertEqual(manifest["director"]["context_sha256"], expected["director"]["context_sha256"])
            self.assertEqual(manifest["review"]["prompt_sha256"], expected["review"]["prompt_sha256"])
            self.assertEqual(manifest["narration"], expected["narration"])


class DerivedIdentityTests(unittest.TestCase):
    """For the current generation the identity hashes are not just recorded — they recompute.

    v31+ build their hashes as digest([prompt, skills, tag]) and digest([tools, skills]), so a
    snapshot can prove its own identity instead of merely remembering it. Older versions chain
    through earlier versions and stay recorded facts.
    """

    def test_derivable_versions_recompute_their_hashes(self):
        checked = []
        for version in versions():
            directory = ASSEMBLED / f"v{version}"
            manifest = read_json(directory / "manifest.json")
            tag = manifest["director"]["prompt_hash_tag"]
            if not tag:
                self.assertNotIn(version, range(31, MAX_VERSION + 1), f"v{version} 应能重算身份哈希")
                continue
            prompt = read_text(directory / manifest["director"]["prompt_file"])
            skills = read_json(directory / manifest["director"]["skills_file"])
            tools = read_json(directory / manifest["director"]["tools_file"])
            self.assertEqual(digest([prompt, skills, tag]), manifest["director"]["prompt_hash"],
                             f"v{version} prompt_hash 重算不符")
            self.assertEqual(digest([tools, skills]), manifest["director"]["tools_hash"],
                             f"v{version} tools_hash 重算不符")
            checked.append(version)
        self.assertEqual(checked, list(range(31, MAX_VERSION + 1)), "可重算的版本范围与预期不符")


class SnapshotMatchesLiveCompositionTests(unittest.TestCase):
    """Snapshot vs the assembly code that is still on the run path.

    Retires at the step that deletes the version ladder: after that there is no second
    implementation to compare against, and SnapshotIdentityTests is the remaining guard.
    """

    def test_snapshot_equals_live_composition(self):
        problems = []
        for version in versions():
            record, raw = probe(version)
            problems.extend(verify_snapshot(version, record, raw, root=str(ASSEMBLED)))
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
