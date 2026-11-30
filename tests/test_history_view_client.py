from pathlib import Path
import shutil,subprocess,unittest


class HistoryViewClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_native_history_protocol(self):
        result=subprocess.run([shutil.which('node'),'--test','tests/js/history_view.test.mjs'],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
