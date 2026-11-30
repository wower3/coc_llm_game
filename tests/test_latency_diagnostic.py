from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from src_test.infrastructure.database.namespace import RuntimeNamespace
from tests.fakes_runtime import MemoryDatabase
from tests import diagnose_runtime_latency as diagnostic


class LatencyDiagnosticTests(unittest.TestCase):
    def run_case(self, *, fail_pool_close=False):
        db=MemoryDatabase();cleaned=[]
        class FakeOwnedSQL(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                cls.namespace=RuntimeNamespace('test_only_');cls.names=()
                cls.factory=staticmethod(MagicMock(side_effect=AssertionError('real SQL forbidden')))
                cls.addClassCleanup(lambda:cleaned.append(True))
        @contextmanager
        def listener(app):yield 'http://fixture.invalid'
        private=Path('.local/agent_evaluations');private.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=private) as directory:
            target=Path(directory)/'result.json'
            client=MagicMock();client.headers={};client.get.return_value=SimpleNamespace(status_code=200)
            close=MagicMock(side_effect=RuntimeError('pool cleanup failed')) if fail_pool_close else MagicMock()
            with patch.object(diagnostic,'MySQLDirectorTests',FakeOwnedSQL), \
                 patch.object(diagnostic,'MySQLUnitOfWork',side_effect=lambda *a,**k:db.work()), \
                 patch.object(diagnostic,'live_app',listener), \
                 patch.object(diagnostic.httpx,'Client') as http, \
                 patch('src_test.infrastructure.database.connection_pool.ConnectionPool.close',close), \
                 patch('sys.argv',['diagnostic','--execute','--pooled','--output',str(target)]),redirect_stdout(StringIO()):
                http.return_value.__enter__.return_value=client
                result=diagnostic.main()
            report=json.loads(target.read_text(encoding='utf-8'))
            self.assertTrue(target.with_suffix('.ownership.json').is_file())
            self.assertEqual(cleaned,[True]);self.assertEqual(report['owned_namespace_remaining'],0)
            self.assertEqual(len(report['results']),4)
            self.assertNotIn('password',json.dumps(report));self.assertNotIn('latency-diagnostic-test-only',json.dumps(report))
            if fail_pool_close:self.assertEqual(report['pool_close_error_type'],'RuntimeError')
            return result

    def test_pooled_diagnostic_preserves_pool_handle_and_always_cleans_owned_namespace(self):
        self.assertEqual(self.run_case(),0)

    def test_pool_close_error_does_not_skip_namespace_cleanup_or_report(self):
        self.run_case(fail_pool_close=True)
