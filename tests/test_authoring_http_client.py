import json
from pathlib import Path
import shutil
import subprocess
import unittest

from tests.authoring_browser_fixture import Fixture,serve


class AuthoringHTTPClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node is required for native HTTP authoring checks')
    def test_real_HTTP_JS_client_recovers_each_committed_write_once(self):
        fixture=Fixture(losses=True);before=fixture.counts();server,thread,listener,url=serve(fixture)
        try:
            result=subprocess.run([shutil.which('node'),'tests/js/authoring_http_client.mjs',url],
                cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertTrue(json.loads(result.stdout)['completed'])
            self.assertEqual(fixture.lost,3)
            after=fixture.counts()
            self.assertEqual(after['scenario_draft_confirmations']-before['scenario_draft_confirmations'],1)
            self.assertEqual(after['releases']-before['releases'],1)
            self.assertEqual(after['scenario_draft_revisions']-before['scenario_draft_revisions'],3)
        finally:
            server.should_exit=True;thread.join(5);listener.close()
            self.assertFalse(thread.is_alive())


if __name__=='__main__':unittest.main()
