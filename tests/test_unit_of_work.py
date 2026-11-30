import unittest
from unittest.mock import MagicMock

from src_test.domain.game.storage import RollbackOnlyError, TransactionStateError
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


class UnitOfWorkTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.factory = MagicMock(return_value=self.connection)

    def test_default_exit_rolls_back_and_closes(self):
        with MySQLUnitOfWork(self.factory):
            pass
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_explicit_commit_is_terminal(self):
        with MySQLUnitOfWork(self.factory) as work:
            work.commit()
            with self.assertRaises(TransactionStateError):
                work.sessions.get("room")
        self.connection.commit.assert_called_once()
        self.connection.rollback.assert_not_called()
        self.connection.close.assert_called_once()

    def test_begin_failure_closes_and_propagates(self):
        error = RuntimeError("begin failed")
        self.connection.begin.side_effect = error
        with self.assertRaises(RuntimeError) as caught:
            with MySQLUnitOfWork(self.factory):
                self.fail("must not enter")
        self.assertIs(caught.exception, error)
        self.connection.close.assert_called_once()

    def test_caught_query_failure_poisoning_prevents_commit(self):
        cursor = self.connection.cursor.return_value.__enter__.return_value
        error = RuntimeError("query failed")
        cursor.execute.side_effect = error
        with MySQLUnitOfWork(self.factory) as work:
            with self.assertRaises(RuntimeError) as caught:
                work.sessions.get("room")
            self.assertIs(caught.exception, error)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_called_once()

    def test_commit_failure_rolls_back_and_propagates(self):
        self.connection.commit.side_effect = RuntimeError("commit failed")
        with self.assertRaisesRegex(RuntimeError, "commit failed"):
            with MySQLUnitOfWork(self.factory) as work:
                work.commit()
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_work_cannot_be_reentered(self):
        work = MySQLUnitOfWork(self.factory)
        with work:
            pass
        with self.assertRaises(TransactionStateError):
            with work:
                pass
        self.factory.assert_called_once()

    def test_query_error_is_preserved_if_disconnect_also_breaks_rollback_and_close(self):
        error = RuntimeError("original query timeout")
        self.connection.rollback.side_effect = RuntimeError("socket already closed")
        self.connection.close.side_effect = RuntimeError("close also failed")
        with self.assertRaises(RuntimeError) as caught:
            with MySQLUnitOfWork(self.factory) as work:
                raise error
        self.assertIs(caught.exception, error)
        self.connection.close.assert_called_once()
        with self.assertRaises(TransactionStateError):
            work.commit()

    def test_ambiguous_commit_error_survives_failed_cleanup(self):
        error = RuntimeError("original commit response lost")
        self.connection.commit.side_effect = error
        self.connection.rollback.side_effect = RuntimeError("disconnected rollback")
        with self.assertRaises(RuntimeError) as caught:
            with MySQLUnitOfWork(self.factory) as work:
                work.commit()
        self.assertIs(caught.exception, error)
        self.connection.commit.assert_called_once()
        self.connection.close.assert_called_once()

    def test_cleanup_failure_without_primary_error_is_not_silenced(self):
        error = RuntimeError("rollback failed")
        self.connection.rollback.side_effect = error
        with self.assertRaises(RuntimeError) as caught:
            with MySQLUnitOfWork(self.factory) as work:
                pass
        self.assertIs(caught.exception, error)
        self.connection.close.assert_called_once()
        with self.assertRaises(TransactionStateError):
            work.commit()

    def test_close_failure_without_primary_error_is_reported(self):
        error = RuntimeError("close failed")
        self.connection.close.side_effect = error
        with self.assertRaises(RuntimeError) as caught:
            with MySQLUnitOfWork(self.factory):
                pass
        self.assertIs(caught.exception, error)

    def test_caught_domain_failure_can_explicitly_forbid_partial_commit(self):
        with MySQLUnitOfWork(self.factory) as work:
            work.mark_rollback_only()
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        self.connection.commit.assert_not_called()
        self.connection.rollback.assert_called_once()

    def test_namespace_rejects_sql_injection_and_unbounded_identifiers(self):
        for prefix in ("coc_; DROP TABLE players;", "coc-", "UPPER_", "x" * 40 + "_", ""):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                RuntimeNamespace(prefix)


if __name__ == "__main__":
    unittest.main()
