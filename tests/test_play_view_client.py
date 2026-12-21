from pathlib import Path
import shutil
import subprocess
import unittest


class PlayViewClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node required for play-view validation')
    def test_native_play_view_contract(self):
        result=subprocess.run([shutil.which('node'),'--test','tests/js/play_view.test.mjs','tests/js/case_status.test.mjs'],cwd=Path(__file__).resolve().parents[1],
            capture_output=True,text=True,encoding='utf-8',timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
