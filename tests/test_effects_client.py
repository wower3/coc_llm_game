from pathlib import Path
import shutil
import subprocess
import unittest


class EffectsClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for effects checks")
    def test_node_effect_queue(self):
        result = subprocess.run([shutil.which("node"), "--test", "tests/js/effects.test.mjs"],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding="utf-8",timeout=45)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
