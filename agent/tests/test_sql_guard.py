"""The SQL guard: what it lets through and what it refuses.

No warehouse and no network: the guard only parses text.
"""

import unittest

from agent.sql_guard import MAX_SQL_CHARS, SqlRejected, check_sql


class Accepts(unittest.TestCase):

    def test_plain_select(self):
        checked = check_sql("select count(*) from gold.obt_orders where has_items")
        self.assertEqual(checked.tables, ("gold.obt_orders",))
        self.assertIn("gold.obt_orders", checked.executed)

    def test_cte(self):
        checked = check_sql(
            "with sales as (select order_id, total_order_value from gold.obt_orders) "
            "select sum(total_order_value) from sales"
        )
        # `sales` is a CTE, not a table: only the gold table is reported.
        self.assertEqual(checked.tables, ("gold.obt_orders",))

    def test_join_of_gold_tables_and_subquery(self):
        checked = check_sql(
            "select s.seller_state, sum(f.item_total_value) "
            "from gold.fct_order_items as f "
            "inner join gold.dim_seller as s on f.seller_key = s.seller_key "
            "where f.order_id in (select order_id from gold.obt_orders where is_late) "
            "group by all order by 2 desc limit 5"
        )
        self.assertEqual(
            checked.tables, ("gold.dim_seller", "gold.fct_order_items", "gold.obt_orders")
        )

    def test_union(self):
        check_sql("select 1 as n from gold.dim_date union all select 2 from gold.dim_date")

    def test_trailing_semicolon_is_one_statement(self):
        check_sql("select 1 from gold.dim_date;")

    def test_schema_name_is_case_insensitive(self):
        self.assertEqual(check_sql("select 1 from GOLD.Obt_Orders").tables, ("gold.obt_orders",))

    def test_configured_catalog_is_accepted(self):
        check_sql("select 1 from main.gold.obt_orders", catalog="main")

    def test_query_in_parentheses(self):
        checked = check_sql("(select order_id from gold.obt_orders) order by 1 limit 3")
        self.assertEqual(checked.tables, ("gold.obt_orders",))

    def test_hint_is_dropped_not_misread_as_a_table(self):
        checked = check_sql("select /*+ BROADCAST(y) */ count(*) from gold.obt_orders as y")
        self.assertNotIn("BROADCAST", checked.executed.upper())
        self.assertEqual(checked.tables, ("gold.obt_orders",))

    def test_common_functions_sqlglot_does_not_model(self):
        check_sql("select format_number(sum(total_order_value), 2), make_date(2017, 1, 1), "
                  "weekday(purchase_date), mean(review_score), std(review_score) from gold.obt_orders")

    def test_lateral_explode_and_lateral_subquery(self):
        check_sql("select t.n from gold.obt_orders lateral view explode(array(1, 2)) t as n")
        check_sql("select z.n from gold.obt_orders as o, lateral "
                  "(select count(*) as n from gold.fct_order_items as f where f.order_id = o.order_id) as z")

    def test_clock_functions(self):
        check_sql("select current_date(), current_timestamp(), current_timezone() from gold.dim_date")

    def test_apostrophe_written_with_a_backslash_survives(self):
        checked = check_sql(r"select count(*) from gold.obt_orders where customer_city = 'sant\'ana do livramento'")
        self.assertIn(r"'sant\'ana do livramento'", checked.executed)
        self.assertNotIn("CONCAT", checked.executed.upper())

    def test_regenerated_text_of_date_functions(self):
        """What is sent for the date functions a model is likely to write.

        Pinned so that a sqlglot upgrade that starts rewriting one of them
        shows up here, not as a wrong number.
        """
        cases = {
            "datediff(DAY, purchase_date, delivered_date)": "DATEDIFF(DAY, purchase_date, delivered_date)",
            "datediff(day, cast(purchased_at as date), cast(delivered_to_customer_at as date))":
                "DATEDIFF(DAY, CAST(purchased_at AS DATE), CAST(delivered_to_customer_at AS DATE))",
            "timestampdiff(HOUR, purchased_at, approved_at)": "TIMESTAMPDIFF(HOUR, purchased_at, approved_at)",
            "date_trunc('month', purchased_at)": "DATE_TRUNC('MONTH', purchased_at)",
            "trunc(purchase_date, 'MM')": "TRUNC(purchase_date, 'MM')",
            "date_add(purchase_date, 3)": "DATE_ADD(purchase_date, 3)",
            "add_months(purchase_date, 1)": "ADD_MONTHS(purchase_date, 1)",
            "months_between(delivered_date, purchase_date)": "MONTHS_BETWEEN(delivered_date, purchase_date)",
            "date_format(purchase_date, 'yyyy-MM')": "DATE_FORMAT(purchase_date, 'yyyy-MM')",
            "to_date(purchased_at)": "TO_DATE(purchased_at)",
            "year(purchase_date)": "YEAR(purchase_date)",
            "extract(year from purchase_date)": "EXTRACT(YEAR FROM purchase_date)",
            "dayofweek(purchase_date)": "DAYOFWEEK(purchase_date)",
            "last_day(purchase_date)": "LAST_DAY(purchase_date)",
            "delivered_date - purchase_date": "delivered_date - purchase_date",
        }
        for written, sent in cases.items():
            executed = check_sql(f"select {written} as x from gold.obt_orders").executed
            self.assertEqual(executed, f"SELECT {sent} AS x FROM gold.obt_orders", msg=written)

    def test_databricks_functions(self):
        check_sql(
            "select trunc(purchase_date, 'MM'), count_if(is_late) / count(*) "
            "from gold.obt_orders where has_delivery_measures group by all"
        )

    def test_comments_are_removed_from_what_runs(self):
        checked = check_sql("select 1 from gold.dim_date -- ; drop table gold.dim_date")
        self.assertNotIn("drop", checked.executed.lower())
        self.assertNotIn("--", checked.executed)
        checked = check_sql("select 1 /* ; delete from gold.dim_date */ from gold.dim_date")
        self.assertNotIn("delete", checked.executed.lower())


class Refuses(unittest.TestCase):

    def refused(self, sql, catalog=None):
        with self.assertRaises(SqlRejected, msg=sql):
            check_sql(sql, catalog=catalog)

    def test_dml(self):
        self.refused("insert into gold.obt_orders select * from gold.obt_orders")
        self.refused("update gold.obt_orders set order_status = 'x'")
        self.refused("delete from gold.obt_orders")
        self.refused("merge into gold.obt_orders t using gold.obt_orders s on t.order_id = s.order_id "
                     "when matched then delete")
        self.refused("truncate table gold.obt_orders")

    def test_ddl(self):
        self.refused("drop table gold.obt_orders")
        self.refused("create table gold.x as select * from gold.obt_orders")
        self.refused("create or replace view gold.v as select 1")
        self.refused("alter table gold.obt_orders add column x int")

    def test_cte_in_front_of_a_write(self):
        self.refused("with a as (select 1 as x) insert into gold.t select * from a")

    def test_select_into(self):
        # sqlglot would regenerate this as CREATE TABLE.
        self.refused("select * into gold.t from gold.obt_orders")

    def test_several_statements(self):
        self.refused("select 1 from gold.dim_date; select 2 from gold.dim_date")
        self.refused("select 1 from gold.dim_date; drop table gold.dim_date")

    def test_comment_closing_early_exposes_a_second_statement(self):
        self.refused("select 1 from gold.dim_date /* note */; drop table gold.dim_date -- end")

    def test_other_schemas(self):
        self.refused("select * from bronze.orders")
        self.refused("select * from silver.stg_olist__orders")
        self.refused("select * from snapshots.snap_sellers")
        self.refused("select * from information_schema.tables")
        self.refused("select * from system.information_schema.tables")
        self.refused("select * from gold.obt_orders o join bronze.orders b on o.order_id = b.order_id")
        self.refused("select (select count(*) from bronze.orders) from gold.dim_date")
        self.refused("with a as (select * from bronze.orders) select * from a")

    def test_table_without_schema(self):
        self.refused("select * from obt_orders")

    def test_other_catalog(self):
        self.refused("select * from other.gold.obt_orders", catalog="main")
        # No catalog configured: a three-part name cannot be verified.
        self.refused("select * from main.gold.obt_orders")

    def test_table_named_by_a_string(self):
        self.refused("select * from identifier('bronze.orders')")
        self.refused("select * from table_changes('bronze.orders', 0)")
        self.refused("select * from delta.`/Volumes/main/bronze/landing/orders`")
        self.refused("select * from csv.`/Volumes/main/bronze/landing/orders/x.csv`")

    def test_table_valued_functions(self):
        self.refused("select * from read_files('/Volumes/main/bronze/landing/orders')")
        self.refused("select * from range(10)")

    def test_functions_that_leak_or_reach_out(self):
        self.refused("select current_user() from gold.dim_date")
        self.refused("select current_user from gold.dim_date")
        self.refused("select session_user() from gold.dim_date")
        self.refused("select secret('scope', 'key') from gold.dim_date")
        self.refused("select ai_query('endpoint', order_id) from gold.obt_orders")
        self.refused("select http_request(conn => 'c', method => 'GET', path => '/') from gold.dim_date")
        self.refused("select java_method('java.lang.System', 'getenv', 'X') from gold.dim_date")

    def test_user_defined_function(self):
        self.refused("select gold.some_function(order_id) from gold.obt_orders")
        self.refused("select main.gold.some_function(order_id) from gold.obt_orders", catalog="main")

    def test_statements_that_are_not_queries(self):
        for sql in (
            "set statement_timeout = 100000",
            "use schema bronze",
            "describe gold.obt_orders",
            "show tables in bronze",
            "explain select 1 from gold.dim_date",
            "execute immediate 'drop table gold.dim_date'",
            "grant select on schema gold to `someone`",
            "call some_procedure()",
            "optimize gold.obt_orders",
            "vacuum gold.obt_orders",
        ):
            self.refused(sql)

    def test_two_argument_datediff(self):
        # Would be regenerated as DATEDIFF(DAY, start, end): whole 24-hour
        # periods between timestamps, not calendar days.
        self.refused("select avg(datediff(delivered_to_customer_at, purchased_at)) from gold.obt_orders")
        self.refused("select date_diff(delivered_date, purchase_date) from gold.obt_orders")
        self.refused("select DATEDIFF ( coalesce(delivered_date, purchase_date), purchase_date ) from gold.obt_orders")
        with self.assertRaises(SqlRejected) as caught:
            check_sql("select datediff(delivered_date, purchase_date) from gold.obt_orders")
        self.assertIn("days_to_deliver", str(caught.exception))
        # three arguments, and nested calls with commas of their own, are fine
        check_sql("select datediff(DAY, coalesce(purchase_date, delivered_date), delivered_date) from gold.obt_orders")

    def test_doubled_apostrophe_and_adjacent_strings(self):
        # Would be regenerated as CONCAT('sant', 'ana'): the apostrophe is lost.
        self.refused("select count(*) from gold.obt_orders where customer_city = 'sant''ana'")
        self.refused("select 'a' 'b' from gold.dim_date")
        with self.assertRaises(SqlRejected) as caught:
            check_sql("select count(*) from gold.obt_orders where customer_city = 'sant''ana'")
        self.assertIn("backslash", str(caught.exception))

    def test_bare_names_that_are_functions(self):
        # Parsed as columns, run by Databricks as functions.
        self.refused("select user as u from gold.obt_orders limit 1")
        self.refused("select USER from gold.obt_orders")
        self.refused("select `user` from gold.obt_orders")
        self.refused("select session_user from gold.obt_orders")
        self.refused("select current_catalog, current_schema from gold.obt_orders")
        self.refused("select count(*) from gold.obt_orders where order_status = user")
        # a real column of that name on a table alias would be allowed
        check_sql("select o.order_status as user_status from gold.obt_orders as o")

    def test_unknown_functions(self):
        # A user-defined function without a schema cannot be told from a
        # built-in sqlglot does not know, so both are refused.
        self.refused("select my_udf(order_id) from gold.obt_orders")
        self.refused("select some_new_builtin(order_id) from gold.obt_orders")
        self.refused("select transform(order_id) using 'cat' from gold.obt_orders")

    def test_lateral_with_anything_else(self):
        self.refused("select 1 from gold.obt_orders lateral view my_udtf(order_id) t as c")
        self.refused("select 1 from gold.obt_orders join lateral range(10)")

    def test_stream(self):
        self.refused("select * from stream(gold.obt_orders)")
        self.refused("select * from stream gold.obt_orders")

    def test_workspace_and_session_information(self):
        for expression in ("current_metastore()", "current_version()", "version()", "current_catalog()",
                           "current_schema()", "current_database()", "input_file_name()",
                           "input_file_block_start()", "current_recipient('x')",
                           "is_member('admins')", "is_account_group_member('admins')",
                           "current_oauth_custom_identity_claim('x')"):
            self.refused(f"select {expression} from gold.obt_orders limit 1")

    def test_metadata_column(self):
        self.refused("select o._metadata.file_path from gold.obt_orders as o limit 1")
        self.refused("select _metadata from gold.obt_orders limit 1")
        self.refused("select _METADATA.file_name from gold.obt_orders limit 1")

    def test_time_travel(self):
        self.refused("select * from gold.obt_orders version as of 1")
        self.refused("select * from gold.obt_orders timestamp as of '2026-01-01'")
        self.refused("select * from gold.obt_orders for system_time as of '2026-01-01'")
        self.refused("select * from gold.obt_orders@v1")

    def test_parameters(self):
        self.refused("select * from gold.obt_orders where order_id = :id")
        self.refused("select * from gold.obt_orders where order_id = ?")

    def test_locking_read(self):
        self.refused("select * from gold.obt_orders for update")

    def test_empty_unparseable_and_oversized(self):
        self.refused("")
        self.refused("   ;  ")
        self.refused("-- only a comment")
        self.refused("select from where")
        self.refused("select 1 from gold.dim_date where " + "1 = 1 and " * MAX_SQL_CHARS + "1 = 1")

    def test_any_internal_error_is_a_refusal(self):
        # Whatever goes wrong inside the parser or the generator, the
        # statement is refused: never run, never a crash for the caller.
        from unittest import mock
        with mock.patch("agent.sql_guard.sqlglot.parse", side_effect=RecursionError("deep")):
            self.refused("select 1 from gold.dim_date")
        with mock.patch("sqlglot.expressions.Expression.sql", side_effect=KeyError("x")):
            self.refused("select 1 from gold.dim_date")

    def test_reason_is_given(self):
        with self.assertRaises(SqlRejected) as caught:
            check_sql("select * from bronze.orders")
        self.assertIn("gold", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
