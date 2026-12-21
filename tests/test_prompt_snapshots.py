"""Only current and previous release snapshots remain available for comparison."""
import json
from hashlib import sha256
from dataclasses import asdict
from pathlib import Path
import unittest
from history.harness import prompt_source as archived
from src_test.service.harness import prompt_source, versions

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / 'tests/prompt_baseline.json'

class RetainedSnapshotTests(unittest.TestCase):
    def tearDown(self):
        archived.clear_cache()
        prompt_source.clear_cache()

    def test_baseline_and_archive_offer_only_two_versions(self):
        baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
        self.assertEqual(tuple(sorted(map(int, baseline['versions']))), versions.RETAINED_DIRECTOR_VERSIONS)
        self.assertEqual(archived.available(), versions.RETAINED_DIRECTOR_VERSIONS)
        self.assertEqual(prompt_source.available(), (versions.CURRENT_DIRECTOR_VERSION,))

    def test_retained_snapshots_match_their_identity_baseline(self):
        baseline = json.loads(BASELINE.read_text(encoding='utf-8'))['versions']
        for version in versions.RETAINED_DIRECTOR_VERSIONS:
            with self.subTest(version=version):
                frozen = archived.snapshot(version)
                expected = baseline[str(version)]
                for side in ('director', 'review'):
                    item = getattr(frozen, side)
                    for key in ('prompt_hash', 'tools_hash', 'schema_hash', 'configuration_hash'):
                        self.assertEqual(item.identity[key], expected[side][key])
                    self.assertEqual(sha256(item.prompt.encode()).hexdigest(), expected[side]['prompt_sha256'])
                self.assertEqual(frozen.review_version, expected['review_version'])

    def test_discarded_snapshots_are_refused_even_if_old_files_remain(self):
        # Physical cleanup can be blocked; availability must not depend on that cleanup.
        for version in (0, 9, 31, 33, versions.PREVIOUS_DIRECTOR_VERSION - 1):
            with self.subTest(version=version), self.assertRaises(archived.SnapshotUnavailable):
                archived.snapshot(version)

    def test_current_package_remains_identical_to_its_retained_reference(self):
        self.assertEqual(asdict(prompt_source.snapshot()), asdict(archived.snapshot(versions.CURRENT_DIRECTOR_VERSION)))
