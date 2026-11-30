import unittest
from unittest.mock import patch

from src_test.config.settings import DatabaseSettings
from src_test.infrastructure.database.runtime_connection import mysql_connection_factory


class RuntimeConnectionTests(unittest.TestCase):
    def settings(self):
        return DatabaseSettings(host="test.invalid", port=3306, user="test-only", password="test-only", database="test-only")

    def test_factory_stays_lazy_and_default_timeouts_are_unchanged(self):
        with patch("src_test.infrastructure.database.runtime_connection.pymysql.connect") as connect:
            factory = mysql_connection_factory(self.settings())
            connect.assert_not_called()
            factory()
            self.assertEqual(connect.call_args.kwargs["read_timeout"], 10)
            self.assertEqual(connect.call_args.kwargs["connect_timeout"], 5)
            self.assertEqual(connect.call_args.kwargs["write_timeout"], 10)

    def test_explicit_read_wait_is_bounded_and_never_connects_on_invalid_input(self):
        with patch("src_test.infrastructure.database.runtime_connection.pymysql.connect") as connect:
            for value in (True, 0, -1, 301, "180"):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    mysql_connection_factory(self.settings(), read_timeout=value)
            connect.assert_not_called()
            mysql_connection_factory(self.settings(), read_timeout=180)()
            self.assertEqual(connect.call_args.kwargs["read_timeout"], 180)
