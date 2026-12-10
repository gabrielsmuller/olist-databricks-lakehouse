"""run_sql without a warehouse: the driver call is replaced by a stub."""

import datetime as dt
import decimal
import os
import unittest
from unittest import mock

from agent.sql_guard import SqlRejected
from agent.warehouse import (
    MAX_CELL_CHARS, ConfigurationError, GoldWarehouse, WarehouseError, cap_cell, json_safe,
)

ENV = {
    "DATABRICKS_HOST": "dbc-abc123.cloud.example.invalid",
    "DATABRICKS_HTTP_PATH": "/sql/1.0/warehouses/0123456789abcdef",
    "DATABRICKS_TOKEN": "placeholder-not-a-secret",
    "DATABRICKS_CATALOG": "main",
}


def warehouse(**kwargs):
    with mock.patch.dict(os.environ, ENV, clear=True):
        return GoldWarehouse(**kwargs)


class JsonSafe(unittest.TestCase):

    def test_values(self):
        self.assertEqual(json_safe(decimal.Decimal("14738387.06")), "14738387.06")
        self.assertEqual(json_safe(dt.date(2018, 7, 31)), "2018-07-31")
        self.assertEqual(json_safe(dt.datetime(2018, 7, 31, 12, 0)), "2018-07-31T12:00:00")
        self.assertIs(json_safe(True), True)
        self.assertIsNone(json_safe(None))
        self.assertEqual(json_safe(3), 3)
        self.assertEqual(json_safe(float("nan")), "nan")
        self.assertEqual(json_safe([decimal.Decimal("1.50")]), ["1.50"])


class CellLimit(unittest.TestCase):

    def test_short_values_are_untouched(self):
        self.assertEqual(cap_cell("SP"), ("SP", False))
        self.assertEqual(cap_cell(12), (12, False))
        self.assertEqual(cap_cell([1, 2]), ([1, 2], False))
        self.assertEqual(cap_cell(None), (None, False))

    def test_long_text_is_cut_and_says_so(self):
        value, cut = cap_cell("x" * 5000)
        self.assertTrue(cut)
        self.assertTrue(value.startswith("x" * MAX_CELL_CHARS))
        self.assertIn("[cut: the value has 5000 characters]", value)
        self.assertLess(len(value), MAX_CELL_CHARS + 60)

    def test_long_array_is_cut(self):
        value, cut = cap_cell([{"order_id": "a" * 32} for _ in range(100)])
        self.assertTrue(cut)
        self.assertIsInstance(value, str)

    def test_whole_table_in_one_cell(self):
        # select to_json(collect_list(struct(*))) from gold.dim_customer
        wh = warehouse()
        wh._execute = lambda statement: (["j"], [["[" + "{},".join(["x"] * 20000) + "]"]], False)
        result = wh.run("select to_json(collect_list(struct(*))) as j from gold.dim_customer")
        self.assertTrue(result.cells_cut)
        self.assertLess(len(result.rows[0][0]), MAX_CELL_CHARS + 60)


class Running(unittest.TestCase):

    def test_checked_statement_is_what_runs(self):
        wh = warehouse()
        seen = []

        def execute(statement):
            seen.append(statement)
            return ["n"], [[1]], False

        wh._execute = execute
        result = wh.run("select count(*) as n from gold.obt_orders -- a comment")
        self.assertEqual(seen, [result.sql_executed])
        self.assertNotIn("--", result.sql_executed)
        self.assertEqual(result.sql_submitted, "select count(*) as n from gold.obt_orders -- a comment")
        self.assertEqual((result.columns, result.rows, result.row_count), (["n"], [[1]], 1))
        self.assertEqual(result.tables, ("gold.obt_orders",))

    def test_refused_statement_never_reaches_the_driver(self):
        wh = warehouse()
        wh._execute = mock.Mock()
        for sql in ("drop table gold.obt_orders", "select * from bronze.orders",
                    "select 1 from gold.dim_date; select 2 from gold.dim_date",
                    "select * from other.gold.obt_orders"):
            with self.assertRaises(SqlRejected):
                wh.run(sql)
        wh._execute.assert_not_called()

    def test_configured_catalog_may_be_named(self):
        wh = warehouse()
        wh._execute = lambda statement: (["n"], [[1]], False)
        wh.run("select 1 as n from main.gold.dim_date")

    def test_row_limit(self):
        wh = warehouse(max_rows=3)

        class Cursor:
            description = [("n",)]
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, statement): pass
            def fetchmany(self, size):
                self.asked = size
                return [(i,) for i in range(size)]   # as many as asked for

        cursor = Cursor()
        wh._connection = mock.Mock(cursor=lambda: cursor)
        result = wh.run("select date_day as n from gold.dim_date")
        self.assertEqual(cursor.asked, 4)          # one more, to detect the cut
        self.assertEqual(result.row_count, 3)
        self.assertTrue(result.truncated)

    def test_driver_error_is_masked(self):
        wh = warehouse()

        def execute(statement):
            raise RuntimeError(
                "[TABLE_OR_VIEW_NOT_FOUND] at https://dbc-abc123.cloud.example.invalid"
                "/sql/1.0/warehouses/0123456789abcdef for someone@example.com "
                "query 01f0aaaabbbbccccddddeeeeffff0000 Config: host=dbc-abc123, token=placeholder-not-a-secret"
            )

        wh._execute = execute
        with self.assertRaises(WarehouseError) as caught:
            wh.run("select 1 from gold.no_such_table")
        text = str(caught.exception)
        # the statement that was sent travels with the error
        self.assertEqual(caught.exception.sql_executed, "SELECT 1 FROM gold.no_such_table")
        self.assertIn("TABLE_OR_VIEW_NOT_FOUND", text)
        for hidden in ("dbc-abc123", "0123456789abcdef", "someone@example.com",
                       "placeholder-not-a-secret", "01f0aaaabbbbccccddddeeeeffff0000"):
            self.assertNotIn(hidden, text)


class Reconnecting(unittest.TestCase):

    def run_failing(self, error):
        wh = warehouse()
        connection = mock.Mock()
        connection.cursor.side_effect = error
        wh._connection = connection
        with self.assertRaises(WarehouseError):
            wh.run("select 1 from gold.dim_date")
        return wh, connection

    def test_connection_error_discards_the_connection(self):
        class RequestError(Exception):
            pass

        wh, connection = self.run_failing(RequestError("session expired"))
        self.assertIsNone(wh._connection)            # the next call reconnects
        connection.close.assert_called_once()

    def test_next_call_opens_a_new_connection(self):
        wh, _ = self.run_failing(OSError("connection reset"))
        cursor = mock.MagicMock()
        cursor.__enter__.return_value = cursor
        cursor.fetchmany.return_value = [(1,)]
        cursor.description = [("n",)]
        fresh = mock.Mock(cursor=lambda: cursor)
        wh._connect = mock.Mock(return_value=fresh)
        self.assertEqual(wh.run("select 1 as n from gold.dim_date").rows, [[1]])
        wh._connect.assert_called_once()

    def test_statement_error_keeps_the_connection(self):
        class ServerOperationError(Exception):
            pass

        wh, connection = self.run_failing(ServerOperationError("[UNRESOLVED_COLUMN]"))
        self.assertIs(wh._connection, connection)
        connection.close.assert_not_called()

    def test_broken_connection_that_cannot_be_closed(self):
        wh = warehouse()
        connection = mock.Mock()
        connection.cursor.side_effect = OSError("gone")
        connection.close.side_effect = OSError("gone")
        wh._connection = connection
        with self.assertRaises(WarehouseError):
            wh.run("select 1 from gold.dim_date")
        self.assertIsNone(wh._connection)


class HostMasking(unittest.TestCase):

    def check(self, host):
        with mock.patch.dict(os.environ, {**ENV, "DATABRICKS_HOST": host}, clear=True):
            wh = GoldWarehouse()
        self.assertEqual(wh._host, "dbc-abc123.cloud.example.invalid")
        text = wh.mask("failed at https://dbc-abc123.cloud.example.invalid/sql/1.0/warehouses/"
                       "0123456789abcdef and again at dbc-abc123")
        self.assertNotIn("dbc-abc123", text)
        self.assertNotIn("example.invalid", text)
        self.assertNotIn("0123456789abcdef", text)

    def test_bare_host(self):
        self.check("dbc-abc123.cloud.example.invalid")

    def test_host_with_scheme_and_trailing_slash(self):
        self.check("https://dbc-abc123.cloud.example.invalid/")
        self.check("HTTPS://dbc-abc123.cloud.example.invalid")
        self.check("dbc-abc123.cloud.example.invalid/")

    def test_connects_to_the_bare_name(self):
        with mock.patch.dict(os.environ, {**ENV, "DATABRICKS_HOST": "https://dbc-abc123.cloud.example.invalid/"},
                             clear=True):
            wh = GoldWarehouse()
        fake_sql = mock.Mock()
        with mock.patch.dict("sys.modules", {"databricks": mock.Mock(sql=fake_sql), "databricks.sql": fake_sql}):
            wh._connect()
        self.assertEqual(fake_sql.connect.call_args.kwargs["server_hostname"], "dbc-abc123.cloud.example.invalid")


class Configuration(unittest.TestCase):

    def test_missing_variable(self):
        env = dict(ENV)
        del env["DATABRICKS_HTTP_PATH"]
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigurationError) as caught:
                GoldWarehouse()
        self.assertIn("DATABRICKS_HTTP_PATH", str(caught.exception))

    def test_agent_token_is_preferred(self):
        with mock.patch.dict(os.environ, {**ENV, "DATABRICKS_AGENT_TOKEN": "read-only-placeholder"},
                             clear=True):
            self.assertEqual(GoldWarehouse()._token, "read-only-placeholder")
        self.assertEqual(warehouse()._token, "placeholder-not-a-secret")

    def test_catalog_must_be_an_identifier(self):
        with mock.patch.dict(os.environ, {**ENV, "DATABRICKS_CATALOG": "main; drop"}, clear=True):
            with self.assertRaises(ConfigurationError):
                GoldWarehouse()

    def test_connection_is_scoped_to_gold_with_a_timeout(self):
        wh = warehouse(timeout_seconds=45)
        fake_sql = mock.Mock()
        with mock.patch.dict("sys.modules", {"databricks": mock.Mock(sql=fake_sql),
                                             "databricks.sql": fake_sql}):
            wh._connect()
        kwargs = fake_sql.connect.call_args.kwargs
        self.assertEqual(kwargs["catalog"], "main")
        self.assertEqual(kwargs["schema"], "gold")
        self.assertEqual(kwargs["session_configuration"], {"STATEMENT_TIMEOUT": "45"})


if __name__ == "__main__":
    unittest.main()
