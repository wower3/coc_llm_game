"""Opt-in real MySQL checks in a unique, exclusively owned table namespace.

No existing runtime or legacy tables are migrated or written. All newly
created namespace tables are removed by registered cleanup, including failures.
"""

import os
import re
import unittest
from unittest.mock import patch
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.storage import (
    GameEventRecord, OutboxRecord, RollbackOnlyError, SessionRecord, VersionConflict,
)
from src_test.infrastructure.database import migrations
from src_test.infrastructure.database.migrations import MigrationError, MigrationRunner, migration_lock_name
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLStorageTests(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings().database
        self.factory = mysql_connection_factory(self.settings)
        self.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        self.names = [self.namespace.table(s) for s in
                      ("schema_migrations", "sessions", "state_records", "game_events", "outbox")]
        self.marker = self.namespace.prefix + "legacy_marker"
        self.names.append(self.marker)
        connection = self.factory()
        try:
            placeholders = ",".join(["%s"] * len(self.names))
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                               "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + placeholders + ")", self.names)
                self.assertEqual(cursor.fetchone()["n"], 0, "namespace collision; no cleanup ownership taken")
        finally:
            connection.close()
        self.addCleanup(self.cleanup_namespace)
        # Keep B-001 regression scoped to its immutable migration and cleanup list.
        self.runner = MigrationRunner(self.factory, namespace=self.namespace, migrations=(migrations.INITIAL,))

    def cleanup_namespace(self):
        connection = self.factory()
        try:
            for name in reversed(self.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|legacy_marker)", name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                if not name.startswith(self.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
        finally:
            connection.close()

    def work(self):
        return MySQLUnitOfWork(self.factory, namespace=self.namespace)

    def seed(self, session_id="room-1"):
        self.runner.apply()
        with self.work() as work:
            work.sessions.add(SessionRecord(session_id=session_id, scenario_id="storage_test",
                                            scenario_version="test-only", rules_version="test-only"))
            work.commit()

    def event(self, event_id="event-1", session_id="room-1"):
        return GameEventRecord(session_id=session_id, event_id=event_id, state_version=1,
                               category="npc_statement", payload={"text": "他声称看见了人影。"})

    def test_repeatable_migration_preserves_state_and_unrelated_table(self):
        self.assertFalse(self.runner.status()[0]["applied"])
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("CREATE TABLE `" + self.marker + "` (value INT NOT NULL) ENGINE=InnoDB")
                cursor.execute("INSERT INTO `" + self.marker + "` (value) VALUES (%s)", (42,))
            connection.commit()
        finally:
            connection.close()
        self.seed()
        with self.work() as work:
            work.states.put("room-1", "progress", "current", {"phase": "investigation"})
            work.commit()
        self.assertEqual(self.runner.apply(), ())
        self.assertTrue(self.runner.status()[0]["applied"])
        with self.work() as work:
            self.assertEqual(work.states.get("room-1", "progress", "current").payload["phase"], "investigation")
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT value FROM `" + self.marker + "`")
                self.assertEqual(cursor.fetchone()["value"], 42)
        finally:
            connection.close()

    def test_commit_persists_state_events_and_outbox_together(self):
        self.seed()
        text = "守墓人说：'继续调查'; DROP TABLE players; --"
        with self.work() as work:
            work.states.put("room-1", "world", "note", {"text": text})
            work.sessions.advance_version("room-1", 0)
            work.events.append(self.event())
            work.outbox.append(OutboxRecord(session_id="room-1", message_id="message-1",
                                            topic="narration.requested", payload={"text": text}, audience=("actor-1",)))
            work.commit()
        with self.work() as work:
            self.assertEqual(work.sessions.get("room-1").state_version, 1)
            self.assertEqual(work.states.get("room-1", "world", "note").payload["text"], text)
            self.assertEqual(work.events.list("room-1")[0].category, "npc_statement")
            self.assertEqual(work.outbox.pending("room-1")[0].audience, ("actor-1",))

    def test_no_explicit_commit_discards_changes(self):
        self.seed()
        with self.work() as work:
            work.states.put("room-1", "progress", "current", {"phase": "not_committed"})
            work.events.append(self.event())
        with self.work() as work:
            self.assertIsNone(work.states.get("room-1", "progress", "current"))
            self.assertEqual(work.events.list("room-1"), ())

    def test_late_write_failure_rolls_back_all_changes(self):
        self.seed()
        with self.assertRaises(pymysql.IntegrityError):
            with self.work() as work:
                work.states.put("room-1", "character", "actor-1", {"san": 45})
                work.sessions.advance_version("room-1", 0)
                work.events.append(self.event())
                work.outbox.append(OutboxRecord(session_id="room-1", message_id="message-1",
                                                topic="state.updated", payload={}, audience=()))
                work.events.append(self.event())
                work.commit()
        with self.work() as work:
            self.assertIsNone(work.states.get("room-1", "character", "actor-1"))
            self.assertEqual(work.sessions.get("room-1").state_version, 0)
            self.assertEqual(work.events.list("room-1"), ())
            self.assertEqual(work.outbox.pending("room-1"), ())

    def test_catching_database_error_does_not_allow_partial_commit(self):
        self.seed()
        with self.work() as work:
            work.states.put("room-1", "world", "note", {"partial": True})
            with self.assertRaises(pymysql.IntegrityError):
                work.sessions.add(SessionRecord(session_id="room-1", scenario_id="storage_test",
                                                scenario_version="test-only", rules_version="test-only"))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            self.assertIsNone(work.states.get("room-1", "world", "note"))

    def test_stale_versions_cannot_overwrite_or_commit_partial_changes(self):
        self.seed()
        with self.work() as work:
            work.states.put("room-1", "character", "actor-1", {"san": 50})
            work.commit()
        with self.work() as work:
            work.states.put("room-1", "character", "actor-1", {"san": 45}, expected_version=0)
            work.sessions.advance_version("room-1", 0)
            work.commit()
        with self.work() as work:
            work.states.put("room-1", "world", "partial", {})
            with self.assertRaises(VersionConflict):
                work.states.put("room-1", "character", "actor-1", {"san": 1}, expected_version=0)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            self.assertEqual(work.states.get("room-1", "character", "actor-1").payload["san"], 45)
            self.assertIsNone(work.states.get("room-1", "world", "partial"))

    def test_scopes_and_unique_event_ids_are_per_session(self):
        self.seed()
        with self.work() as work:
            work.sessions.add(SessionRecord(session_id="room-2", scenario_id="storage_test",
                                            scenario_version="test-only", rules_version="test-only"))
            for room, value in (("room-1", "A"), ("room-2", "B")):
                work.states.put(room, "world", "same_entity", {"value": value})
                work.events.append(self.event(session_id=room))
            work.commit()
        with self.work() as work:
            self.assertEqual(work.states.get("room-1", "world", "same_entity").payload["value"], "A")
            self.assertEqual(work.states.get("room-2", "world", "same_entity").payload["value"], "B")
            self.assertEqual(len(work.events.list("room-1")), 1)
            self.assertEqual(len(work.events.list("room-2")), 1)

    def test_foreign_key_rejects_orphan_state(self):
        self.runner.apply()
        with self.assertRaises(pymysql.IntegrityError):
            with self.work() as work:
                work.states.put("missing-room", "world", "note", {})

    def test_read_failure_is_not_returned_as_missing_state(self):
        self.seed()
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE `" + self.namespace.table("state_records") + "`")
        finally:
            connection.close()
        with self.assertRaises(pymysql.ProgrammingError):
            with self.work() as work:
                work.states.get("room-1", "world", "note")

    def test_checksum_change_is_rejected(self):
        self.runner.apply()
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(self.namespace.render("UPDATE coc_schema_migrations SET checksum=%s"), ("0" * 64,))
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(MigrationError):
            self.runner.apply()

    def test_wrong_existing_table_is_not_silently_accepted(self):
        connection = self.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute(self.namespace.render("CREATE TABLE coc_sessions (session_id VARCHAR(128) PRIMARY KEY) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"))
        finally:
            connection.close()
        with self.assertRaisesRegex(MigrationError, "columns"):
            self.runner.apply()
        self.assertFalse(self.runner.status()[0]["applied"])

    def test_interrupted_ddl_retries_without_marking_failed_version_applied(self):
        original = migrations._verify_table
        def interrupt(connection, namespace, table):
            if table.suffix == "state_records":
                raise RuntimeError("simulated interruption after DDL")
            return original(connection, namespace, table)
        with patch.object(migrations, "_verify_table", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.runner.apply()
        self.assertFalse(self.runner.status()[0]["applied"])
        self.assertEqual(self.runner.apply(), ("0001_runtime_base",))

    def test_migration_lock_blocks_overlap_and_is_released_on_close(self):
        holder = self.factory()
        try:
            with holder.cursor() as cursor:
                cursor.execute("SELECT DATABASE() AS name")
                name = migration_lock_name(cursor.fetchone()["name"], self.namespace)
                cursor.execute("SELECT GET_LOCK(%s,0) AS acquired", (name,))
                self.assertEqual(cursor.fetchone()["acquired"], 1)
            runner = MigrationRunner(self.factory, namespace=self.namespace,
                                     migrations=(migrations.INITIAL,), lock_timeout=0)
            with self.assertRaisesRegex(MigrationError, "lock"):
                runner.apply()
        finally:
            holder.close()
        self.assertEqual(self.runner.apply(), ("0001_runtime_base",))


if __name__ == "__main__":
    unittest.main()
