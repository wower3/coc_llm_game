from contextlib import redirect_stderr
from io import StringIO
import unittest
from unittest.mock import MagicMock

import pymysql

from tests.mysql_support import connection_attempts


class MySQLConnectionSupportTests(unittest.TestCase):
    def test_reconnects_only_before_returning_a_connection(self):
        connection = MagicMock()
        factory = MagicMock(side_effect=[pymysql.OperationalError(2013, "private-detail"), connection])
        output = StringIO()
        with redirect_stderr(output):
            result = connection_attempts(factory, sleeper=lambda _: None)()
        self.assertIs(result, connection)
        self.assertEqual(factory.call_count, 2)
        connection.cursor.assert_not_called()
        connection.commit.assert_not_called()
        self.assertNotIn("private-detail", output.getvalue())

    def test_authentication_or_other_failures_are_not_retried(self):
        factory = MagicMock(side_effect=pymysql.OperationalError(1045, "private-detail"))
        with self.assertRaises(pymysql.OperationalError):
            connection_attempts(factory, sleeper=lambda _: None)()
        self.assertEqual(factory.call_count, 1)

    def test_reconnects_stop_after_three_connection_attempts(self):
        error = pymysql.OperationalError(2013, "private-detail")
        factory = MagicMock(side_effect=error)
        with redirect_stderr(StringIO()), self.assertRaises(pymysql.OperationalError) as caught:
            connection_attempts(factory, sleeper=lambda _: None)()
        self.assertIs(caught.exception, error)
        self.assertEqual(factory.call_count, 3)


if __name__ == "__main__":
    unittest.main()
