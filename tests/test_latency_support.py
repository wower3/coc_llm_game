import json
import unittest
from unittest.mock import MagicMock
from src_test.infrastructure.database.namespace import RuntimeNamespace
from tests.latency_support import LatencyTrace


class LatencySupportTests(unittest.TestCase):
    def test_transaction_overlap_attributes_only_numeric_owners_and_static_phases(self):
        trace=LatencyTrace();namespace=RuntimeNamespace('safe_')
        first=trace.factory(MagicMock,namespace)();second=trace.factory(MagicMock,namespace)()
        sql='SELECT private_column FROM safe_sessions WHERE session_id=%s FOR UPDATE'
        with trace.section('worker_settlement'):
            first.begin();first.cursor().execute(sql,('PRIVATE_ROOM',))
        with trace.section('http_dossier'):
            second.begin();second.connection.cursor.return_value.execute.side_effect=TimeoutError('PRIVATE_ERROR')
            with self.assertRaises(TimeoutError):second.cursor().execute(sql,('PRIVATE_ROOM',))
            second.rollback()
        first.commit()
        report=trace.transaction_report();encoded=json.dumps(report)
        for value in ('PRIVATE_ROOM','private_column','PRIVATE_ERROR','safe_sessions'):self.assertNotIn(value,encoded)
        overlap=report['lock_overlaps'][0]
        self.assertEqual(overlap['observed_owner_transactions'],(1,));self.assertEqual(overlap['requesting_transaction'],2)
        self.assertFalse(overlap['obtained'])
        holder=next(row for row in report['transactions'] if row['id']==1)
        self.assertEqual((holder['phase'],holder['end']),('worker_settlement','commit'))
        self.assertGreaterEqual(holder['room_lock_to_end_seconds'],0)

    def test_rollback_and_ambiguous_commit_retire_observed_ownership(self):
        for fail in (False,True):
            trace=LatencyTrace();connection=trace.factory(MagicMock,RuntimeNamespace('safe_'))()
            connection.begin();connection.cursor().execute('SELECT * FROM safe_sessions WHERE session_id=%s FOR UPDATE',('private',))
            if fail:
                connection.connection.commit.side_effect=OSError('private')
                with self.assertRaises(OSError):connection.commit()
            else:connection.rollback()
            self.assertEqual(trace.lock_attempt(99,'private'),())
            self.assertEqual(trace.transaction_report()['transactions'][0]['end'],'commit_failed' if fail else 'rollback')

    def test_diagnostic_never_retains_statements_parameters_or_returned_rows(self):
        trace=LatencyTrace();raw=MagicMock();raw.cursor.return_value.execute.return_value=1
        with trace.section('characters_direct'):
            connection=trace.factory(lambda:raw,RuntimeNamespace('safe_'))()
            with connection.cursor() as cursor:
                cursor.execute('SELECT PRIVATE_COLUMN FROM safe_sessions WHERE session_id=%s FOR UPDATE',('SECRET_VALUE',))
        encoded=json.dumps(trace.rows)
        self.assertNotIn('PRIVATE_COLUMN',encoded);self.assertNotIn('SECRET_VALUE',encoded);self.assertNotIn('safe_sessions',encoded)
        self.assertIn('room_lock',encoded)

    def test_connection_and_sql_errors_are_counted_and_not_retried(self):
        trace=LatencyTrace();factory=MagicMock(side_effect=OSError('private diagnostic error'))
        with self.assertRaises(OSError):trace.factory(factory,RuntimeNamespace())()
        factory.assert_called_once();self.assertEqual(trace.rows[-1]['ok'],False)
        raw=MagicMock();raw.cursor.return_value.execute.side_effect=OSError('private query error')
        with self.assertRaises(OSError):
            with trace.factory(lambda:raw,RuntimeNamespace())().cursor() as cursor:cursor.execute('SELECT 1')
        self.assertEqual(trace.rows[-1]['operation'],'select');self.assertEqual(trace.rows[-1]['ok'],False)
        self.assertNotIn('private',json.dumps(trace.rows))
