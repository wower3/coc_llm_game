"""Current frozen input integrity and current-only public loader."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from src_test.service.harness import prompt_source, versions
from tests.test_prompt_recovery import source
ASSEMBLED = prompt_source.ROOT
CURRENT = versions.CURRENT_DIRECTOR_VERSION
class SourceSwitchMixin(unittest.TestCase):
    pass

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


class CurrentSourceTests(unittest.TestCase):
    def test_only_current_version_is_available(self):
        self.assertEqual(prompt_source.available(), (CURRENT,))
        for version in (0, 9, 31, 34, versions.PREVIOUS_DIRECTOR_VERSION, 99):
            with self.subTest(version=version), self.assertRaises(ValueError):
                prompt_source.snapshot(version)

    def test_review_is_current_only(self):
        self.assertEqual(prompt_source.review(versions.CURRENT_REVIEW_VERSION), prompt_source.snapshot().review)
        for version in (6, 20, 21, versions.CURRENT_REVIEW_VERSION - 1, 99):
            with self.subTest(version=version), self.assertRaises(ValueError):
                prompt_source.review(version)

    def test_snapshot_and_auto_read_same_current_input(self):
        with source('snapshot'):
            first = prompt_source.snapshot()
        with source('auto'):
            second = prompt_source.snapshot()
        self.assertEqual(first, second)
        self.assertIsNotNone(first.condition)

    def test_code_or_unknown_mode_is_rejected(self):
        for value in ('code', 'snapshots'):
            with self.subTest(value=value), source(value), self.assertRaises(ValueError):
                prompt_source.mode()
