from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, patch
from src_test.domain.game.storage import RollbackOnlyError
from src_test.infrastructure.database.connection_pool import ConnectionPool, PoolUnavailable
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


class ConnectionPoolTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        def create():
            connection = MagicMock()
            connection.cursor.return_value.fetchall.return_value = []
            self.created.append(connection)
            return connection
        self.pool = ConnectionPool(create, size=2, wait_seconds=.04)
        self.addCleanup(self.pool.close)

    def test_lazy_pool_reuses_exclusive_connection_after_clean_transaction(self):
        self.assertEqual(self.created, [])
        with MySQLUnitOfWork(self.pool) as work:
            work.sessions.get("room")
        with MySQLUnitOfWork(self.pool) as work:
            work.commit()
        self.assertEqual(len(self.created), 1)
        connection = self.created[0]
        connection.ping.assert_called_once_with(reconnect=False)
        self.assertEqual(connection.begin.call_count, 2)
        connection.rollback.assert_called_once()
        connection.commit.assert_called_once()
        connection.close.assert_not_called()

    def test_concurrent_limit_waits_then_fails_without_overflow_connection(self):
        a, b = self.pool(), self.pool()
        with self.assertRaises(PoolUnavailable): self.pool()
        self.assertEqual(len(self.created), 2)
        a.close(); c = self.pool(); self.assertEqual(len(self.created), 2)
        b.close(); c.close()

    def test_waiter_gets_a_released_connection_exclusively(self):
        pool = ConnectionPool(self.pool.factory, size=1, wait_seconds=1)
        self.addCleanup(pool.close)
        first = pool(); entered = Event()
        def acquire():
            entered.set(); value = pool(); value.close(); return True
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(acquire); self.assertTrue(entered.wait(1))
            self.assertFalse(result.done()); first.close(); self.assertTrue(result.result(timeout=1))
        self.assertEqual(len(self.created), 1)

    def test_unfinished_lease_rolls_back_before_reuse_and_old_handles_fail(self):
        lease = self.pool(); cursor = lease.cursor()
        cursor.execute("SELECT %s", ("private",)); lease.close()
        self.created[0].rollback.assert_called_once()
        next_lease = self.pool()
        with self.assertRaises(PoolUnavailable): cursor.execute("SELECT 1")
        with self.assertRaises(PoolUnavailable): lease.commit()
        next_lease.close()

    def test_failed_health_check_is_discarded_before_any_business_operation(self):
        self.pool().close(); self.created[0].ping.side_effect = OSError("offline")
        lease = self.pool()
        self.assertEqual(len(self.created), 2); self.created[0].close.assert_called_once()
        self.created[1].cursor.assert_not_called(); lease.close()

    def test_query_failure_is_not_replayed_and_poisoned_transaction_is_discarded(self):
        lease = self.pool(); connection = self.created[0]; lease.close()
        cursor = connection.cursor.return_value
        cursor.execute.side_effect = RuntimeError("query failed")
        with self.assertRaisesRegex(RuntimeError, "query failed"):
            with MySQLUnitOfWork(self.pool) as work: work.sessions.get("room")
        self.assertEqual(cursor.execute.call_count, 1)
        connection.close.assert_called_once()
        self.assertEqual(self.pool.total, 0)

    def test_ambiguous_commit_discards_without_reconnect_or_replay(self):
        lease = self.pool(); connection = self.created[0]; lease.close()
        connection.commit.side_effect = OSError("commit response lost")
        with self.assertRaisesRegex(OSError, "commit response lost"):
            with MySQLUnitOfWork(self.pool) as work: work.commit()
        connection.commit.assert_called_once(); connection.close.assert_called_once()
        self.assertEqual(len(self.created), 1)

    def test_begin_and_rollback_failure_close_physical_connection(self):
        for operation in ("begin", "rollback"):
            pool = ConnectionPool(self.pool.factory, size=1)
            lease = pool(); connection = self.created[-1]; lease.close()
            getattr(connection, operation).side_effect = OSError("broken "+operation)
            with self.assertRaises(OSError):
                with MySQLUnitOfWork(pool): pass
            self.assertEqual(pool.total, 0); connection.close.assert_called_once(); pool.close()

    def test_idle_and_lifetime_expiry_close_then_create_fresh_connection(self):
        now = [0]
        pool = ConnectionPool(self.pool.factory, idle_seconds=2, lifetime_seconds=4, clock=lambda: now[0])
        first = pool(); first.close(); now[0] = 3
        second = pool(); self.created[0].close.assert_called_once()
        now[0] = 8; second.close(); self.created[1].close.assert_called_once()
        self.assertEqual(pool.total, 0); pool.close()

    def test_shutdown_closes_idle_and_later_returns_without_reopening(self):
        a, b = self.pool(), self.pool(); a.close(); self.pool.close()
        self.created[0].close.assert_called_once(); self.created[1].close.assert_not_called()
        b.close(); self.created[1].close.assert_called_once()
        with self.assertRaises(PoolUnavailable): self.pool()
        self.assertEqual(self.pool.total, 0)

    def test_factory_failure_releases_capacity_and_shutdown_during_creation_discards(self):
        pool = ConnectionPool(MagicMock(side_effect=OSError("connect failed")), size=1)
        with self.assertRaises(OSError): pool()
        self.assertEqual(pool.total, 0)
        def close_during_create():
            pool.close(); return MagicMock()
        pool.factory = close_during_create
        with self.assertRaises(PoolUnavailable): pool()
        self.assertEqual(pool.total, 0)

    def test_invalid_bounds_and_cross_process_reuse_fail_closed(self):
        for kwargs in ({"size":True},{"size":33},{"wait_seconds":0},{"idle_seconds":float('nan')}):
            with self.assertRaises(ValueError): ConnectionPool(lambda: None, **kwargs)
        lease = self.pool()
        with patch("src_test.infrastructure.database.connection_pool.os.getpid", return_value=-1):
            with self.assertRaises(PoolUnavailable): self.pool()
            with self.assertRaises(PoolUnavailable): lease.begin()
            self.pool.close(); self.created[0].close.assert_not_called()
        lease.close()
