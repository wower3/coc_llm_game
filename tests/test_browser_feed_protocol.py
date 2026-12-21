"""Run browser protocol modules in Node; this is not real-browser UI acceptance."""

from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required for browser protocol checks")
class BrowserFeedProtocolTests(unittest.TestCase):
    def test_browser_modules_protocol_suite(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([shutil.which("node"),"--test","--test-reporter=tap","tests/js/runtime_feed.test.mjs"],cwd=root,
            text=True,encoding="utf-8",capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn("# fail 0",result.stdout)


if __name__=="__main__":unittest.main()
