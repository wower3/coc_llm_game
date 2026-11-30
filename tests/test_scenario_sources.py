import json
from pathlib import Path
import tempfile
import unittest

from src_test.infrastructure.content.scenario_loader import SourceVerificationError, load_scenario_draft
from tests.test_scenario import sample


class ScenarioSourceTests(unittest.TestCase):
    def write_package(self, root):
        data = sample()
        data["sources"][0]["path"] = "source.md"
        path = root / "draft.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path, data["excerpts"][0]["text"]

    def test_loads_matching_source_without_publishing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, text = self.write_package(root)
            (root / "source.md").write_text("# Header\n" + text + "\n", encoding="utf-8")
            self.assertEqual(load_scenario_draft(path, source_root=root).status, "draft")

    def test_missing_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, _ = self.write_package(root)
            with self.assertRaisesRegex(SourceVerificationError, "missing"):
                load_scenario_draft(path, source_root=root)

    def test_altered_quote_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, _ = self.write_package(root)
            (root / "source.md").write_text("Different source", encoding="utf-8")
            with self.assertRaisesRegex(SourceVerificationError, "does not match"):
                load_scenario_draft(path, source_root=root)

    def test_active_guardian_draft_has_matching_original_sources(self):
        root = Path(__file__).resolve().parents[1]
        for relative in ("cemetery_guardian/scenario.json", "cemetery_guardian/0.1.0-draft.2/scenario.json"):
            with self.subTest(path=relative):
                package = load_scenario_draft(root / "scenarios/drafts" / relative, source_root=root)
                self.assertEqual(package.status, "draft")


if __name__ == "__main__":
    unittest.main()
