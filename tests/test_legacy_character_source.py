from copy import deepcopy
import unittest
from unittest.mock import MagicMock

from pydantic import ValidationError

from src_test.infrastructure.content.legacy_character_source import ATTRIBUTES, LegacyCharacterSource


class LegacyCharacterSourceTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.source = LegacyCharacterSource(lambda: self.connection)
        self.row = dict(id="legacy-source", name="测试调查员", hit_points=10, magic_points=8, sanity=50,
                        luck=35, **{key: 50 for key in ATTRIBUTES})
        self.skills = {"id": "legacy-source", "skill_001": 40, "skill_002": None}

    def test_read_only_parameterized_snapshot_with_content_revision(self):
        before = deepcopy((self.row, self.skills))
        self.cursor.fetchone.side_effect = [self.row, self.skills, self.row, self.skills]
        source_id = "card-id'; UPDATE players SET sanity=0; --"
        first = self.source.get(source_id)
        second = self.source.get(source_id)
        self.assertEqual(first, second)
        self.assertEqual(first.source_id, source_id)
        self.assertTrue(first.source_revision.startswith("sha256:"))
        self.assertEqual(first.sheet.skills, {"skill_001": 40})
        self.assertEqual((self.row, self.skills), before)
        for call in self.cursor.execute.call_args_list:
            sql = call.args[0]
            self.assertTrue(sql.startswith(("SELECT", "SET TRANSACTION", "START TRANSACTION READ ONLY")))
            self.assertNotIn(source_id, sql)
            if sql.startswith("SELECT"):
                self.assertEqual(call.args[1], (source_id,))
        self.connection.commit.assert_not_called()
        self.assertEqual(self.connection.rollback.call_count, 2)
        self.assertEqual(self.connection.close.call_count, 2)

    def test_missing_source_returns_none_and_closes(self):
        self.cursor.fetchone.return_value = None
        self.assertIsNone(self.source.get("missing"))
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_missing_skills_are_not_silently_replaced_by_zero(self):
        self.cursor.fetchone.side_effect = [self.row, None]
        with self.assertRaises(ValueError):
            self.source.get("legacy-source")
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_database_error_propagates_instead_of_becoming_missing(self):
        error = RuntimeError("test-query-failure")
        self.cursor.execute.side_effect = error
        with self.assertRaises(RuntimeError) as caught:
            self.source.get("legacy-source")
        self.assertIs(caught.exception, error)
        self.connection.rollback.assert_called_once()
        self.connection.close.assert_called_once()

    def test_invalid_resource_is_not_defaulted(self):
        self.row["sanity"] = None
        self.cursor.fetchone.side_effect = [self.row, self.skills]
        with self.assertRaises(ValidationError):
            self.source.get("legacy-source")
        self.connection.close.assert_called_once()

    def test_table_prefix_is_maintenance_configuration_and_validated(self):
        for prefix in ("x_; DROP TABLE players;", "Upper_", "bad-", "x" * 40 + "_"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                LegacyCharacterSource(lambda: self.connection, table_prefix=prefix)


if __name__ == "__main__":
    unittest.main()
