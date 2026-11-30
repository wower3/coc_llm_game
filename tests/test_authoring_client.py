"""Native JavaScript author lifecycle and transport checks; no model or database."""
from pathlib import Path
import shutil
import subprocess
import unittest


class AuthoringClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node is required for authoring client checks')
    def test_node_authoring_protocol(self):
        result=subprocess.run([shutil.which('node'),'--test','tests/js/authoring.test.mjs'],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=40)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)


if __name__=='__main__':unittest.main()
