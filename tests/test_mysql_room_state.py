"""Real B-004 state checks. Runtime and legacy fixtures share an owned prefix."""

import os
import re
import unittest
from uuid import uuid4

from src_test.config.settings import load_settings
from src_test.domain.game.room_state import CharacterRuntime, ItemHolder, NPCState, StateInvariantError, Vitals, WorldState
from src_test.domain.game.storage import RollbackOnlyError, VersionConflict
from src_test.infrastructure.content.legacy_character_source import ATTRIBUTES, LegacyCharacterSource
from src_test.infrastructure.database.migrations import ACCESS, INITIAL, MigrationRunner
from src_test.infrastructure.database.namespace import RuntimeNamespace
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory
from src_test.infrastructure.database.unit_of_work import MySQLUnitOfWork
from src_test.service.room_state_service import RoomStateService
from tests.mysql_support import connection_attempts
from tests.room_state_fixtures import seed_rooms


@unittest.skipUnless(os.getenv("COC_RUN_MYSQL_TESTS") == "1", "explicit MySQL integration opt-in required")
class MySQLRoomStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.factory = staticmethod(connection_attempts(mysql_connection_factory(load_settings().database)))
        cls.namespace = RuntimeNamespace("coc_test_" + uuid4().hex[:16] + "_")
        cls.names = tuple(cls.namespace.table(s) for s in
            (("schema_migrations",) + tuple(t.suffix for m in (INITIAL, ACCESS) for t in m.tables)))
        cls.names += (cls.namespace.prefix + "players", cls.namespace.prefix + "skills")
        connection = cls.factory()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("namespace collision; cleanup ownership not taken")
        finally:
            connection.close()
        cls.addClassCleanup(cls.cleanup_namespace)
        MigrationRunner(cls.factory, namespace=cls.namespace, migrations=(INITIAL, ACCESS)).apply()
        connection = cls.factory()
        try:
            with connection.cursor() as cursor:
                fields = ("id VARCHAR(128) PRIMARY KEY", "name VARCHAR(128) NOT NULL") + tuple(
                    key + " INT NOT NULL" for key in (*ATTRIBUTES, "hit_points", "magic_points", "sanity", "luck"))
                cursor.execute("CREATE TABLE `" + cls.namespace.prefix + "players` (" + ",".join(fields) + ") ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4")
                cursor.execute("CREATE TABLE `" + cls.namespace.prefix + "skills` (id VARCHAR(128) PRIMARY KEY,skill_001 INT) ENGINE=InnoDB")
                cursor.execute("INSERT INTO `" + cls.namespace.prefix + "players` VALUES (" + ",".join(["%s"] * 14) + ")",
                    ("source-card", "测试调查员", *([55] * 8), 10, 8, 50, 35))
                cursor.execute("INSERT INTO `" + cls.namespace.prefix + "skills` VALUES (%s,%s)", ("source-card", 40))
            connection.commit()
        finally:
            connection.close()
        cls.source = LegacyCharacterSource(cls.factory, table_prefix=cls.namespace.prefix)
        cls.initial_baseline = cls.source.get("source-card")

    @classmethod
    def cleanup_namespace(cls):
        connection = cls.factory()
        try:
            for name in reversed(cls.names):
                if not re.fullmatch(r"coc_test_[a-f0-9]{16}_(schema_migrations|sessions|state_records|game_events|outbox|users|auth_sessions|room_members|character_controls|players|skills)", name):
                    raise RuntimeError("refusing cleanup outside owned test namespace")
                if not name.startswith(cls.namespace.prefix):
                    raise RuntimeError("namespace ownership mismatch")
                with connection.cursor() as cursor:
                    cursor.execute("DROP TABLE IF EXISTS `" + name + "`")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME IN (" + ",".join(["%s"] * len(cls.names)) + ")", cls.names)
                if cursor.fetchone()["n"]:
                    raise RuntimeError("test table cleanup incomplete")
        finally:
            connection.close()

    @classmethod
    def work(cls):
        return MySQLUnitOfWork(cls.factory, namespace=cls.namespace)

    def setUp(self):
        self.prefix = uuid4().hex[:12] + "-"
        self.room = self.prefix + "room-a"
        self.other_room = self.prefix + "room-b"
        with self.work() as work:
            self.owner, self.player, self.other = seed_rooms(work, initial_baseline=self.initial_baseline, id_prefix=self.prefix)
            work.commit()

    def editor(self, work, room=None, version=1):
        return RoomStateService.for_turn(work, self.player, room or self.room,
                                        "character-shared", expected_state_version=version)

    def test_character_world_npc_item_and_source_are_independent(self):
        with self.work() as work:
            editor = self.editor(work)
            current = editor.character("character-shared").value.current
            sheet = current.sheet.model_copy(update={"vitals": Vitals(hit_points=9, magic_points=8, sanity=45, luck=35)})
            editor.update_character("character-shared", CharacterRuntime(sheet=sheet, location_id="loc_b"), expected_version=0)
            editor.put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=5), expected_version=0)
            editor.put_npc("npc-shared", NPCState(name="测试人物", location_id="loc_b"), expected_version=0)
            editor.transfer_item("item-shared", ItemHolder(kind="location", id="loc_a"),
                ItemHolder(kind="character", id="character-shared"), expected_version=0)
            self.assertEqual(editor.state_version, 2)
            work.commit()
        with self.work() as work:
            changed = self.editor(work, version=2)
            original = self.editor(work, room=self.other_room)
            self.assertEqual(changed.character("character-shared").value.current.sheet.vitals.sanity, 45)
            self.assertEqual(changed.character("character-shared").value.baseline, self.initial_baseline)
            self.assertEqual(original.character("character-shared").value.current.sheet.vitals.sanity, 50)
            self.assertEqual(original.world().value.elapsed_minutes, 0)
            self.assertEqual(original.npc("npc-shared").value.location_id, "loc_a")
            self.assertEqual(original.item("item-shared").value.holder.kind, "location")
            self.assertEqual(changed.item("item-shared").value.quantity, 2)
        self.assertEqual(self.source.get("source-card"), self.initial_baseline)

    def test_caught_domain_failure_rolls_back_all_state_and_version(self):
        with self.work() as work:
            editor = self.editor(work)
            current = editor.character("character-shared").value.current
            sheet = current.sheet.model_copy(update={"vitals": Vitals(hit_points=9, magic_points=8, sanity=45, luck=35)})
            editor.update_character("character-shared", CharacterRuntime(sheet=sheet), expected_version=0)
            with self.assertRaises(StateInvariantError):
                editor.put_npc("bad-location", NPCState(name="测试", location_id="unknown"))
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            editor = self.editor(work)
            self.assertEqual(editor.character("character-shared").value.current.sheet.vitals.sanity, 50)
            self.assertEqual(editor.character("character-shared").version, 0)
            self.assertEqual(work.sessions.get(self.room).state_version, 1)

    def test_stale_room_and_record_versions_cannot_partially_commit(self):
        with self.work() as work:
            with self.assertRaises(VersionConflict):
                self.editor(work, version=0)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            editor = self.editor(work)
            editor.put_world(WorldState(location_ids=("loc_a", "loc_b"), elapsed_minutes=5), expected_version=0)
            with self.assertRaises(VersionConflict):
                editor.put_npc("npc-shared", NPCState(name="不应提交"), expected_version=99)
            with self.assertRaises(RollbackOnlyError):
                work.commit()
        with self.work() as work:
            editor = self.editor(work)
            self.assertEqual(editor.world().value.elapsed_minutes, 0)
            self.assertEqual(editor.npc("npc-shared").value.location_id, "loc_a")
            self.assertEqual(work.sessions.get(self.room).state_version, 1)


if __name__ == "__main__":
    unittest.main()
