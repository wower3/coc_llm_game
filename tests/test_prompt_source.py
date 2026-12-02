"""Prompts can come from the frozen snapshot instead of being recomposed by the version ladder.

`HARNESS_PROMPT_SOURCE` picks the source. The switch is the whole point of the exercise, so the
tests here are about equivalence and refusal, not about file layout (that is `test_prompt_snapshots`):

* every frozen version loads, and the identity it reports equals the recorded baseline;
* an edited text file, or an edited tool list, is refused by name instead of running;
* a reviewer version that maps to more than one directory is refused unless the caller pins the
  director version — this is the v9 case and it must stay loud, not be guessed;
* composing from the snapshot yields the same profiles as composing in code, for the current
  version and for the mounting rules that a text file cannot express.

These all retire together with the ladder (S3); until then they are what makes the switch
trustworthy enough to use.
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src_test.adapter.runtime_services import assemble_harness
from src_test.config.settings import DatabaseSettings, ModelSettings, Settings
from src_test.service.harness import prompt_source
from tests.director_fixtures import ScriptedDirectorModel
from tests.fakes_runtime import MemoryDatabase

ROOT = Path(__file__).resolve().parents[1]
ASSEMBLED = ROOT / "src_test" / "service" / "harness" / "assembled"
BASELINE = ROOT / "tests" / "prompt_baseline.json"
CURRENT = 35


def baseline():
    return json.loads(BASELINE.read_text(encoding="utf-8"))["versions"]


def settings(max_revisions=16):
    model = ModelSettings("test-only", "", "https://unused.invalid", 0.1, 0.1)
    return Settings(director=model, summary=model, database=DatabaseSettings("", 3306, "", "", ""),
                    max_model_calls=48, max_revisions=max_revisions)


def compose(version=CURRENT, budget_multiplier=1, max_revisions=16):
    """One harness, built the way the runtime builds it, with a model that never runs."""
    harness = assemble_harness(
        MemoryDatabase().work, settings(max_revisions),
        director_model=ScriptedDirectorModel([]), review_model=ScriptedDirectorModel([]),
        narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
        condition_model=ScriptedDirectorModel([]), director_semantic_version=version,
        budget_multiplier=budget_multiplier)
    return harness.reviewed_director


class SourceSwitchMixin(unittest.TestCase):
    def use(self, mode):
        self.addCleanup(os.environ.pop, prompt_source.MODE_ENV, None)
        os.environ[prompt_source.MODE_ENV] = mode
        prompt_source.clear_cache()


class LoadedIdentitiesTests(SourceSwitchMixin):
    def test_every_frozen_version_reports_the_recorded_identity(self):
        recorded = baseline()
        for version in prompt_source.available():
            with self.subTest(version=version):
                snap = prompt_source.snapshot(version)
                entry = recorded[str(version)]
                self.assertEqual(snap.director.identity["prompt_hash"], entry["director"]["prompt_hash"])
                self.assertEqual(snap.director.identity["tools_hash"], entry["director"]["tools_hash"])
                self.assertEqual(snap.director.schema_hash, entry["director"]["schema_hash"])
                self.assertEqual(snap.review.identity["prompt_hash"], entry["review"]["prompt_hash"])
                self.assertEqual(snap.review_version, entry["review_version"])

    def test_condition_side_only_exists_where_the_harness_builds_it(self):
        for version in prompt_source.available():
            with self.subTest(version=version):
                if version >= 31:
                    self.assertIsNotNone(prompt_source.snapshot(version).condition)
                else:
                    self.assertIsNone(prompt_source.snapshot(version).condition)
                    with self.assertRaises(prompt_source.SnapshotUnavailable):
                        prompt_source.condition(version)

    def test_missing_version_says_which_one(self):
        with self.assertRaises(prompt_source.SnapshotUnavailable) as caught:
            prompt_source.snapshot(99)
        self.assertIn("99", str(caught.exception))

    def test_unknown_source_name_is_a_configuration_error(self):
        self.use("snapshots")
        with self.assertRaises(ValueError):
            prompt_source.mode()


class ReviewerLookupTests(unittest.TestCase):
    def test_a_reviewer_version_shared_by_one_payload_is_resolved_alone(self):
        # v33 and v34 both use reviewer version 21 and agree; no pin needed.
        self.assertEqual(prompt_source.review(21), prompt_source.review(21, 33))
        self.assertEqual(prompt_source.review(21), prompt_source.review(21, 34))

    def test_a_reviewer_version_with_two_payloads_refuses_to_guess(self):
        # v9 turns on tool-contract guidance at reviewer version 6 while v7/v8 do not.
        with self.assertRaises(prompt_source.SnapshotMismatch) as caught:
            prompt_source.review(6)
        self.assertIn("snapshot_version", str(caught.exception))
        self.assertNotEqual(prompt_source.review(6, 9), prompt_source.review(6, 7))

    def test_unfrozen_reviewer_version_says_so(self):
        with self.assertRaises(prompt_source.SnapshotUnavailable):
            prompt_source.review(99)


class IntegrityTests(SourceSwitchMixin):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ASSEMBLED / f"v{CURRENT}", self.root / f"v{CURRENT}")
        patcher = mock.patch.object(prompt_source, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(prompt_source.clear_cache)
        prompt_source.clear_cache()

    def directory(self):
        return self.root / f"v{CURRENT}"

    def test_edited_prompt_text_is_refused(self):
        path = self.directory() / "director.prompt.md"
        path.write_text(path.read_text(encoding="utf-8") + "\n多出来的一行", encoding="utf-8", newline="\n")
        prompt_source.clear_cache()
        with self.assertRaises(prompt_source.SnapshotMismatch) as caught:
            prompt_source.snapshot(CURRENT)
        self.assertIn("director.prompt.md", str(caught.exception))

    def test_edited_tool_list_is_refused(self):
        path = self.directory() / "director.tools.json"
        tools = json.loads(path.read_text(encoding="utf-8"))
        tools.append({"name": "extra", "description": "not in the original", "parameters": {}})
        path.write_text(json.dumps(tools, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8", newline="\n")
        prompt_source.clear_cache()
        with self.assertRaises(prompt_source.SnapshotMismatch) as caught:
            prompt_source.snapshot(CURRENT)
        self.assertIn("director.tools.json", str(caught.exception))

    def test_edited_review_schema_is_refused(self):
        # The schema is what accepts or rejects the reviewer's reply, so an edited copy would not
        # be "a different prompt", it would be a different judge.
        path = self.directory() / "review.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema["title"] = "edited"
        path.write_text(json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8", newline="\n")
        prompt_source.clear_cache()
        with self.assertRaises(prompt_source.SnapshotMismatch) as caught:
            prompt_source.snapshot(CURRENT)
        self.assertIn("review.schema.json", str(caught.exception))

    def test_untouched_copy_still_loads(self):
        prompt_source.clear_cache()
        self.assertEqual(prompt_source.snapshot(CURRENT).version, CURRENT)


class CompositionEquivalenceTests(SourceSwitchMixin):
    """What the snapshot gives a runner must equal what the ladder gives it, field by field."""

    def test_director_and_reviewer_identity_match_the_code_source(self):
        # v9 is the composition the deployed harness builds, so it is compared alongside the
        # newest version rather than trusting one case to stand for the whole ladder.
        for version in (9, CURRENT):
            with self.subTest(version=version):
                self.use("code")
                live = compose(version)
                self.use("snapshot")
                frozen = compose(version)
                self.assertEqual(live.director.prompt, frozen.director.prompt)
                self.assertEqual(live.director.context_prompt, frozen.director.context_prompt)
                self.assertEqual(list(live.director.tools), list(frozen.director.tools))
                self.assertEqual(live.director.skill_packages or {}, frozen.director.skill_packages or {})
                # Not text only: `load_skill` answers from it at runtime.
                self.assertEqual(live.director.progress_skill, frozen.director.progress_skill)
                self.assertEqual(live.director.profile.model_dump(mode="json"),
                                 frozen.director.profile.model_dump(mode="json"))
                self.assertEqual(live.reviewer.prompt, frozen.reviewer.prompt)
                self.assertEqual(live.reviewer.fact_summary_prompt, frozen.reviewer.fact_summary_prompt)
                # The schema decides whether a reply is accepted; a stale one turns every reply
                # into a format repair and burns the revision budget.
                self.assertEqual(live.reviewer.schema, frozen.reviewer.schema)
                self.assertEqual(live.reviewer.profile.model_dump(mode="json"),
                                 frozen.reviewer.profile.model_dump(mode="json"))
                if live.condition_agent is None:
                    self.assertIsNone(frozen.condition_agent)
                else:
                    self.assertEqual(live.condition_agent.profile, frozen.condition_agent.profile)
                    self.assertEqual(live.condition_agent.path_profile, frozen.condition_agent.path_profile)

    def test_runtime_switches_restored_after_loading(self):
        self.use("snapshot")
        frozen = compose()
        # Parked during the ladder so its version gates skip, restored before the object is used.
        self.assertEqual(frozen.director.semantic_version, CURRENT)
        self.assertTrue(frozen.director.tool_contracts_v2)
        self.assertTrue(frozen.director.semantic_view)
        self.assertEqual(frozen.reviewer.semantic_version, 22)
        # v9 is the version where contract guidance is on; parking must not lose it.
        ninth = compose(9)
        self.assertEqual(ninth.reviewer.semantic_version, 6)
        self.assertTrue(ninth.reviewer.contract_guidance)

    def test_resume_runners_are_built_from_their_own_frozen_version(self):
        # The ladder keeps older runners so work stored under an older profile can continue.
        # Under the snapshot source they must still exist and still report their own identity.
        self.use("snapshot")
        current = compose()
        self.assertTrue(current.director.legacy_scene_runners)
        recorded = baseline()
        for runner in current.director.legacy_scene_runners:
            version = runner.semantic_version
            self.assertEqual(runner.profile.prompt_hash, recorded[str(version)]["director"]["prompt_hash"],
                             f"v{version} legacy runner does not match its recorded identity")

    def test_a_scaled_context_drops_only_the_versions_it_pins(self):
        # Versions before v31 fold the context prompt into their prompt_hash, and the context
        # grows with the execution budget. At multiplier 2 those older versions can no longer be
        # rebuilt truthfully, so their resume runners are dropped — but the harness must still
        # build, because one unusable sibling must not cost the whole turn.
        self.use("code")
        self.assertEqual([runner.semantic_version
                          for runner in compose(budget_multiplier=2, max_revisions=4).director.legacy_scene_runners],
                         list(range(34, 21, -1)))
        self.use("snapshot")
        current = compose(budget_multiplier=2, max_revisions=4)
        self.assertEqual([runner.semantic_version for runner in current.director.legacy_scene_runners],
                         [34, 33, 32, 31])
        recorded = baseline()
        for runner in current.director.legacy_scene_runners:
            self.assertEqual(runner.profile.prompt_hash, recorded[str(runner.semantic_version)]["director"]["prompt_hash"])
        self.assertEqual(current.director.profile.prompt_hash, recorded[str(CURRENT)]["director"]["prompt_hash"])

    def test_the_pre_contract_resume_runner_is_not_frozen(self):
        # v9 ships with the v2 tool contracts and keeps a second, earlier composition of itself
        # so records written before them can continue. The snapshot froze one composition per
        # version, so that extra runner is absent here: such a record is re-planned, not resumed.
        self.use("code")
        self.assertIsNotNone(compose(9).director.legacy_contract_runner)
        self.use("snapshot")
        ninth = compose(9)
        self.assertIsNone(ninth.director.legacy_contract_runner)
        self.assertEqual(ninth.director.profile.prompt_hash, baseline()["9"]["director"]["prompt_hash"])

    def test_non_default_mounting_is_refused_by_name(self):
        self.use("snapshot")
        with self.assertRaises(prompt_source.SnapshotUnavailable) as caught:
            assemble_harness(
                MemoryDatabase().work, settings(),
                director_model=ScriptedDirectorModel([]), review_model=ScriptedDirectorModel([]),
                narration_model=ScriptedDirectorModel([]), output_model=ScriptedDirectorModel([]),
                condition_model=ScriptedDirectorModel([]), director_semantic_version=CURRENT,
                mount_memory=False)
        self.assertIn(prompt_source.MODE_ENV, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
