from pathlib import Path
import shutil,subprocess,unittest


class ReadRetryClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_bounded_pure_read_recovery_and_no_write_replay(self):
        result=subprocess.run([shutil.which('node'),'--test','tests/js/read_retry.test.mjs'],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
