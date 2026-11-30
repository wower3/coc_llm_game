import unittest
from unittest.mock import MagicMock
from src_test.domain.game.storage import TransactionStateError
from src_test.infrastructure.database.read_snapshot import begin_snapshot,snapshot_statement


class ReadSnapshotPolicyTests(unittest.TestCase):
    def test_repeatable_read_is_next_transaction_only_and_database_enforces_read_only(self):
        connection=MagicMock();begin_snapshot(connection)
        statements=[c.args[0] for c in connection.cursor.return_value.__enter__.return_value.execute.call_args_list]
        self.assertEqual(statements,['SET TRANSACTION ISOLATION LEVEL REPEATABLE READ',
            'START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY'])
        connection.begin.assert_not_called()

    def test_only_static_selects_have_final_lock_clause_removed(self):
        self.assertEqual(snapshot_statement('SELECT x FROM table_a WHERE id=%s FOR UPDATE'),
            'SELECT x FROM table_a WHERE id=%s')
        self.assertEqual(snapshot_statement('SELECT x FROM table_a FOR SHARE'),'SELECT x FROM table_a')
        self.assertEqual(snapshot_statement('SELECT x FROM table_a WHERE id=%s LOCK IN SHARE MODE'),
            'SELECT x FROM table_a WHERE id=%s')
        self.assertEqual(snapshot_statement('  select x from table_a lock  in share\nmode  '),
            'select x from table_a')
        self.assertEqual(snapshot_statement("SELECT 'LOCK IN SHARE MODE' AS label"),
            "SELECT 'LOCK IN SHARE MODE' AS label")
        self.assertEqual(snapshot_statement("SELECT 'FOR UPDATE' AS label"),"SELECT 'FOR UPDATE' AS label")
        for value in ('INSERT INTO t VALUES (%s)','UPDATE t SET a=%s','DELETE FROM t','SET x=1','SELECTED x'):
            with self.subTest(value=value),self.assertRaises(TransactionStateError):snapshot_statement(value)
