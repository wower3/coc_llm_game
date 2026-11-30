"""Run meaningful page-state protocol checks without a supplier or database."""
from pathlib import Path
import shutil
import subprocess
import unittest


class PageClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required for page protocol checks")
    def test_node_page_protocols(self):
        result = subprocess.run([shutil.which("node"), "--test", "tests/js/page_session.test.mjs"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
