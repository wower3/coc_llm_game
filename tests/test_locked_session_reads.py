import unittest
from unittest.mock import MagicMock
from src_test.domain.game.storage import RollbackOnlyError, SessionRecord, TransactionStateError, VersionConflict
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


class LockedSessionReadTests(unittest.TestCase):
    def setUp(self):
        self.connection=MagicMock()
        self.cursor=self.connection.cursor.return_value.__enter__.return_value
        self.row={'session_id':'room','scenario_id':'test','scenario_version':'1','rules_version':'test','state_version':1}
        self.cursor.fetchall.return_value=[self.row]
        self.cursor.rowcount=1;self.cursor.lastrowid=0

    def work(self):return MySQLUnitOfWork(lambda:self.connection)

    def test_plain_read_does_not_skip_later_exclusive_lock_or_hide_new_value(self):
        with self.work() as work:
            self.assertEqual(work.sessions.get('room').state_version,1)
            self.cursor.fetchall.return_value=[{**self.row,'state_version':2}]
            self.assertEqual(work.sessions.lock('room').state_version,2)
            self.assertEqual(work.sessions.get('room').state_version,2)
            self.assertEqual(work.sessions.lock('room').state_version,2)
        self.assertEqual(self.cursor.execute.call_count,2)
        self.assertIn('FOR UPDATE',self.cursor.execute.call_args.args[0])

    def test_own_version_update_changes_reused_locked_record(self):
        with self.work() as work:
            work.sessions.lock('room');work.sessions.advance_version('room',1)
            self.assertEqual(work.sessions.get('room').state_version,2)
            self.assertEqual(work.sessions.lock('room').state_version,2)
        self.assertEqual(self.cursor.execute.call_count,2)

    def test_failed_update_poisoning_prevents_reading_a_stale_locked_record(self):
        with self.work() as work:
            work.sessions.lock('room');self.cursor.rowcount=0
            with self.assertRaises(VersionConflict):work.sessions.advance_version('room',1)
            with self.assertRaises(RollbackOnlyError):work.sessions.lock('room')
            with self.assertRaises(RollbackOnlyError):work.sessions.get('room')
        self.connection.commit.assert_not_called()

    def test_new_transaction_rechecks_room_and_old_work_remains_closed(self):
        with self.work() as first:first.sessions.lock('room')
        self.cursor.fetchall.return_value=[{**self.row,'state_version':9}]
        with self.work() as second:self.assertEqual(second.sessions.lock('room').state_version,9)
        self.assertEqual(self.cursor.execute.call_count,2)
        with self.assertRaises(TransactionStateError):first.sessions.get('room')

    def test_missing_row_is_not_saved_and_own_insert_supplies_locked_value(self):
        with self.work() as work:
            self.cursor.fetchall.return_value=[];self.assertIsNone(work.sessions.lock('room'))
            record=SessionRecord.model_validate(self.row);work.sessions.add(record)
            self.assertEqual(work.sessions.lock('room'),record)
        self.assertEqual(self.cursor.execute.call_count,2)
