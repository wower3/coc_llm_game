from pathlib import Path
import shutil
import subprocess
import unittest


class DossierClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required for dossier client checks")
    def test_node_dossier_protocols(self):
        result = subprocess.run([shutil.which("node"), "--test", "tests/js/dossier.test.mjs"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
