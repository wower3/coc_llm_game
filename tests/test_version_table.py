"""The version table, the frozen manifests and the document must agree."""

import json
import unittest
from pathlib import Path

from src_test.service.harness import versions
from scripts import version_table

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "docs/版本管理表.md"


def manifests():
    rows = {}
    for path in (ROOT / "src_test/service/harness/assembled").glob("v*/manifest.json"):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        rows[manifest["version"]] = manifest
    return rows


class VersionTableDocumentTests(unittest.TestCase):
    def test_document_is_up_to_date(self):
        document = DOCUMENT.read_text(encoding="utf-8")
        self.assertEqual(document, version_table.replace(document, version_table.block()),
                         "docs/版本管理表.md 与清单不一致；跑 scripts/version_table.py --write 后重新提交")

    def test_one_row_per_frozen_version(self):
        rows = version_table.collect()
        self.assertEqual([row["version"] for row in rows], sorted(manifests()))


class VersionTableCodeTests(unittest.TestCase):
    def test_every_supported_version_is_frozen(self):
        # The launcher offers a subset of the frozen chain: 9 (legacy contract
        # line) and 17 up.  0-16 stay frozen for reproduction only.
        self.assertLessEqual(set(versions.SUPPORTED_DIRECTOR_VERSIONS), set(manifests()))
        self.assertEqual({v for v in versions.SUPPORTED_DIRECTOR_VERSIONS if v < 17}, {9})
        self.assertEqual(set(versions.SUPPORTED_DIRECTOR_VERSIONS),
                         {9, *range(17, versions.CURRENT_DIRECTOR_VERSION + 1)})

    def test_current_version_is_the_newest_one(self):
        self.assertEqual(versions.CURRENT_DIRECTOR_VERSION, max(manifests()))

    def test_manifest_review_versions_follow_the_ladder(self):
        for version, manifest in manifests().items():
            with self.subTest(version=version):
                self.assertEqual(manifest["review_version"], versions.review_version_for(version))

    def test_condition_agent_starts_where_the_table_says(self):
        for version, manifest in manifests().items():
            with self.subTest(version=version):
                self.assertEqual(bool(manifest.get("scene_condition")), version >= versions.CONDITION_AGENT_FROM)

    def test_legacy_tool_contracts_survive_the_constant_removal(self):
        # v9 predates the v2 contracts but must keep them; the old sentinel was
        # the only thing expressing that, so it is pinned here.
        self.assertTrue(versions.tool_contracts_v2_for(9))
        self.assertFalse(versions.tool_contracts_v2_for(17))
        self.assertFalse(versions.tool_contracts_v2_for(28))
        self.assertTrue(versions.tool_contracts_v2_for(29))
        self.assertTrue(versions.tool_contracts_v2_for(versions.CURRENT_DIRECTOR_VERSION))

    def test_storage_lines(self):
        self.assertEqual(versions.storage_version_for(17), 17)
        self.assertEqual(versions.storage_version_for(30), 17)
        self.assertEqual(versions.storage_version_for(31), 31)
        self.assertEqual(versions.storage_version_for(35), 31)

    def test_launcher_defaults_to_the_current_version(self):
        import argparse

        from scripts import playtest
        parser = playtest.build_parser()
        self.assertEqual(parser.parse_args(["serve"]).harness_version, versions.CURRENT_DIRECTOR_VERSION)
        self.assertEqual(parser.parse_args(["serve"]).budget_multiplier, versions.DEFAULT_BUDGET_MULTIPLIER)
        subparsers = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        version = next(a for a in subparsers.choices["serve"]._actions if a.dest == "harness_version")
        self.assertEqual(tuple(version.choices), versions.SUPPORTED_DIRECTOR_VERSIONS)


if __name__ == "__main__":
    unittest.main()
