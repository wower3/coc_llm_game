import unittest
from unittest.mock import MagicMock
from src_test.domain.game.storage import RollbackOnlyError,TransactionStateError
from src_test.infrastructure.database.read_snapshot import MySQLReadUnitOfWork
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


class ReadSnapshotUnitTests(unittest.TestCase):
    def setUp(self):
        self.connection=MagicMock()
        self.connection.cursor.return_value.__enter__.return_value=self.connection.cursor.return_value
        self.connection.cursor.return_value.fetchall.return_value=[]

    def test_snapshot_authority_queries_share_one_read_only_transaction(self):
        with MySQLReadUnitOfWork(lambda:self.connection) as work:
            self.assertIsNone(work.sessions.lock('room'))
            self.assertIsNone(work.accounts.get('user'))
            self.assertIsNone(work.members.get('room','user'))
            self.assertIsNone(work.controls.get('room','actor'))
            self.assertIsNone(work.releases.get('user','scenario','1'))
            self.assertIsNone(work.releases.by_id('release'))
            self.assertIsNone(work.session_bindings.get('room'))
        statements=[c.args[0] for c in self.connection.cursor.return_value.execute.call_args_list]
        self.assertIn('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY',statements)
        reads=[s for s in statements if s.startswith('SELECT')]
        self.assertEqual(len(reads),7)
        self.assertTrue(all('FOR UPDATE' not in s and 'FOR SHARE' not in s and
            'LOCK IN SHARE MODE' not in s for s in reads))
        self.connection.begin.assert_not_called();self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_accidental_write_is_rejected_before_sql_and_poisons_unit(self):
        with MySQLReadUnitOfWork(lambda:self.connection) as work:
            with self.assertRaises(TransactionStateError):work.sessions.advance_version('room',0)
            with self.assertRaises(RollbackOnlyError):work.commit()
        statements=[c.args[0] for c in self.connection.cursor.return_value.execute.call_args_list]
        self.assertFalse(any(s.startswith('UPDATE') for s in statements))
        self.connection.commit.assert_not_called()

    def test_snapshot_start_failure_closes_lease_and_never_enters_projection(self):
        self.connection.cursor.return_value.execute.side_effect=OSError('unavailable')
        with self.assertRaises(OSError):
            with MySQLReadUnitOfWork(lambda:self.connection):self.fail('must not enter')
        self.connection.close.assert_called_once()

    def test_ordinary_write_authority_still_takes_locks(self):
        with MySQLUnitOfWork(lambda:self.connection) as work:
            work.sessions.lock('room');work.members.get('room','user')
        statements=[c.args[0] for c in self.connection.cursor.return_value.execute.call_args_list]
        self.assertTrue(all(s.endswith('FOR UPDATE') for s in statements))
        self.connection.begin.assert_called_once()
