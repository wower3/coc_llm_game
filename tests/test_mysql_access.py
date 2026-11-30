"""Opt-in B-002 checks; only uniquely owned test tables are created or removed."""

import os
import re
import unittest
from uuid import uuid4

import pymysql

from src_test.config.settings import load_settings
from src_test.domain.game.access import AccessDenied, CharacterControl
from src_test.domain.game.storage import SessionRecord
from src_test.infrastructure.database.migrations import ACCESS, INITIAL, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.infrastructure.security.passwords import ScryptPasswords
from src_test.service.auth_service import AuthService
from src_test.service.session_service import SessionService
from tests.mysql_support import connection_attempts


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory = staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
        cls.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        # Creation order also defines safe reverse-FK cleanup order.
        cls.suffixes = ("schema_migrations",) + tuple(t.suffix for m in (INITIAL, ACCESS) for t in m.tables)
        cls.names = tuple(cls.namespace.table(suffix) for suffix in cls.suffixes)
        connection = cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                               "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" +
                               ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("namespace collision; cleanup ownership not taken")
        finally:
            connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        original = MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL,))
        cls.initial_added = original.apply()
        with cls.work() as work:
            work.sessions.add(SessionRecord(session_id="before-upgrade", scenario_id="storage_test",
                scenario_version="test-only", rules_version="test-only"))
            work.states.put("before-upgrade", "world", "retained", {"value": "keep"})
            work.commit()
        cls.runner = MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL, ACCESS))
        cls.upgrade_added = cls.runner.apply()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls)", name):
                    raise RuntimeError("refusing cleanup outside test namespace")
                if not name.startswith(cls.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                               "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" +
                               ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("test namespace cleanup incomplete")
        finally:
            connection.close()

    def services(self):
        return AuthService(self.work, ScryptPasswords()), SessionService(self.work)

    def seed_room(self):
        auth, rooms = self.services()
        suffix = uuid4().hex[:12]
        password = "mysql-test-password"
        owner = auth.provision("owner-" + suffix, password)
        player = auth.provision("player-" + suffix, password)
        outsider = auth.provision("other-" + suffix, password)
        room = "room-" + suffix
        with self.work() as work:
            rooms.initialize_room(work, SessionRecord(session_id=room, scenario_id="storage_test",
                scenario_version="test-only", rules_version="test-only"), owner)
            work.commit()
        rooms.add_member(owner, room, player.user_id)
        character = rooms.create_character(owner, room, player.user_id)
        return auth, rooms, owner, player, outsider, room, character

    def test_forward_migration_preserves_data_and_is_repeatable(self):
        self.assertEqual(self.initial_added, ("0001_runtime_base",))
        self.assertEqual(self.upgrade_added, ("0002_identity_and_room_access",))
        self.assertEqual(self.runner.apply(), ())
        with self.work() as work:
            self.assertEqual(work.states.get("before-upgrade", "world", "retained").payload, {"value": "keep"})

    def test_real_authentication_stores_digests_and_logout_revokes(self):
        auth, _ = self.services()
        login = "auth-" + uuid4().hex[:12]
        user = auth.provision(login, "mysql-test-password")
        grant = auth.login(login, "mysql-test-password")
        self.assertEqual(auth.authenticate(grant.access_token), user)
        with self.work() as work:
            account = work.accounts.get(user.user_id)
            self.assertTrue(account.password_hash.startswith("scrypt-v1$"))
            self.assertNotIn("mysql-test-password", account.password_hash)
        auth.logout(grant.access_token)
        from src_test.domain.game.access import Unauthenticated
        with self.assertRaises(Unauthenticated):
            auth.authenticate(grant.access_token)

    def test_room_scope_composite_foreign_key_and_atomic_revocation(self):
        _, rooms, owner, player, other, room, character = self.seed_room()
        with self.assertRaises(AccessDenied):
            rooms.room(other, room)
        with self.work() as work, self.assertRaises(AccessDenied):
            rooms.require_actor(work, owner, room, character.character_id)
        # Controller must be an actual member of this SAME room.
        with self.assertRaises(pymysql.IntegrityError):
            with self.work() as work:
                work.controls.add(CharacterControl(session_id=room, character_id="invalid-slot",
                    controller_user_id=other.user_id))
                work.commit()
        # Failure after releasing controls must roll back both changes.
        with self.assertRaises(pymysql.IntegrityError):
            with self.work() as work:
                rooms.require_member(work, owner, room, owner_only=True)
                work.controls.release_all(room, player.user_id)
                work.controls.add(character)  # Duplicate PK, forcing rollback.
                work.commit()
        self.assertEqual(rooms.my_characters(player, room), (character,))
        rooms.remove_member(owner, room, player.user_id)
        with self.assertRaises(AccessDenied):
            rooms.room(player, room)
        rooms.add_member(owner, room, player.user_id)
        self.assertEqual(rooms.my_characters(player, room), ())

    def test_competing_authority_change_waits_for_room_transaction(self):
        _, rooms, owner, player, _, room, character = self.seed_room()
        with self.work() as active:
            rooms.require_actor(active, player, room, character.character_id)
            active.states.put(room, "world", "locked-change", {"value": "committed"})
            # A second real connection must contend on the same room row.
            with self.assertRaises(pymysql.OperationalError) as caught:
                with self.work() as competing:
                    with competing._connection.cursor() as cursor:
                        cursor.execute("SET SESSION innodb_lock_wait_timeout=1")
                    rooms.require_member(competing, owner, room, owner_only=True)
            self.assertEqual(caught.exception.args[0], 1205)
            active.commit()
        rooms.remove_member(owner, room, player.user_id)
        with self.work() as work, self.assertRaises(AccessDenied):
            rooms.require_actor(work, player, room, character.character_id)
        with self.work() as work:
            self.assertEqual(work.states.get(room, "world", "locked-change").payload, {"value": "committed"})


if __name__ == "__main__":
    unittest.main()
