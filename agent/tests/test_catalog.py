"""The metrics catalog against the dbt manifest.

`RealCatalog` reads the committed metrics/catalog.yml and the manifest
`dbt parse` writes (target/manifest.json). In CI it runs after the parse
step. It is the test that fails when a gold column is renamed and the
catalog still names the old one.

The other classes use small hand-written files in fixtures/ to show that
the validator notices each kind of mistake.
"""

import copy
import unittest
from pathlib import Path

from agent.catalog import (
    CatalogError, load_catalog, load_gold_models, manifest_path, metric_sql,
    referenced_columns, validate,
)

FIXTURES = Path(__file__).parent / "fixtures"


class RealCatalog(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not manifest_path().exists():
            raise AssertionError(
                "target/manifest.json is missing. Run `dbt parse` first; it needs no warehouse."
            )
        cls.catalog = load_catalog()
        cls.models = load_gold_models()

    def test_gold_models_are_found_whatever_the_target(self):
        self.assertEqual(
            sorted(self.models),
            ["gold.dim_customer", "gold.dim_date", "gold.dim_product", "gold.dim_seller",
             "gold.fct_order_items", "gold.obt_orders"],
        )

    def test_catalog_agrees_with_the_manifest(self):
        self.assertEqual(validate(self.catalog, self.models), [])

    def test_metrics_the_project_promises_exist(self):
        ids = {metric["id"] for metric in self.catalog["metrics"]}
        for expected in ("revenue", "orders", "average_order_value", "late_delivery_rate",
                         "average_days_to_deliver", "average_review_score", "item_revenue"):
            self.assertIn(expected, ids)
        dimensions = {dimension["id"] for dimension in self.catalog["dimensions"]}
        for expected in ("month", "product_category", "seller_state", "customer_state"):
            self.assertIn(expected, dimensions)

    def test_every_gold_column_has_a_description(self):
        # search_docs is only as good as the descriptions it searches.
        missing = [
            f"{model.table}.{column.name}"
            for model in self.models.values() for column in model.columns.values()
            if not column.description
        ]
        self.assertEqual(missing, [])

    def test_it_is_called_revenue(self):
        text = (Path(__file__).parents[2] / "metrics" / "catalog.yml").read_text(encoding="utf-8")
        self.assertNotIn("net revenue", text.lower())

    def test_dashboard_filters_are_the_catalog_filters(self):
        """The dashboard's datasets and the catalog must count the same rows.

        Compared as text, without the table alias the catalog adds. A change
        to a dashboard query that is not mirrored here fails this test.
        """
        queries = Path(__file__).parents[2] / "dashboards" / "queries"

        def where_of(name):
            sql = (queries / f"{name}.sql").read_text(encoding="utf-8")
            code = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
            return " ".join(code.lower().split())

        def flat(order_set):
            text = self.catalog["order_sets"][order_set]["filter"].lower()
            return " ".join(text.replace("o.", "").replace("f.", "").split())

        self.assertTrue(where_of("sales_orders").endswith("where " + flat("sales_orders")))
        self.assertTrue(where_of("delivered_orders").endswith("where " + flat("measured_deliveries")))
        self.assertTrue(where_of("reviewed_orders").endswith("where " + flat("reviewed_orders")))
        self.assertIn("where f." + flat("sales_items"), where_of("sales_by_category"))


class LoadingTheManifest(unittest.TestCase):

    def test_only_models_configured_for_gold(self):
        models = load_gold_models(FIXTURES / "manifest.json")
        # The manifest's own schema is ci_pr99_gold; the staging view and the
        # test node are left out.
        self.assertEqual(sorted(models), ["gold.dim_seller", "gold.fct_order_items", "gold.obt_orders"])
        self.assertEqual(models["gold.obt_orders"].description, "One row per order, every order. Grain: order_id.")
        self.assertEqual(models["gold.obt_orders"].columns["is_late"].data_type, "boolean")

    def test_missing_manifest_says_what_to_do(self):
        with self.assertRaises(CatalogError) as caught:
            load_gold_models(FIXTURES / "no_such_manifest.json")
        self.assertIn("dbt parse", str(caught.exception))


class Validator(unittest.TestCase):

    def setUp(self):
        self.catalog = load_catalog(FIXTURES / "catalog.yml")
        self.models = load_gold_models(FIXTURES / "manifest.json")

    def problems(self):
        return validate(self.catalog, self.models)

    def metric(self, metric_id):
        return next(m for m in self.catalog["metrics"] if m["id"] == metric_id)

    def test_fixture_is_sound(self):
        self.assertEqual(self.problems(), [])

    def test_unknown_column(self):
        metric = self.metric("revenue")
        metric["expression"] = "sum(o.total_value)"
        metric["columns"]["gold.obt_orders"] = ["total_value", "order_status", "has_items"]
        self.assertTrue(any("gold.obt_orders.total_value is not in the dbt manifest" in p
                            for p in self.problems()))

    def test_unknown_table(self):
        metric = self.metric("revenue")
        metric["columns"] = {"gold.orders": ["total_order_value", "order_status", "has_items"]}
        self.assertTrue(any("gold.orders is not a gold model" in p for p in self.problems()))

    def test_columns_must_match_the_formula(self):
        self.metric("revenue")["columns"]["gold.obt_orders"] = ["total_order_value", "order_status"]
        self.assertTrue(any("does not match the SQL" in p and "has_items" in p
                            for p in self.problems()))

    def test_formula_must_be_a_query_on_gold(self):
        metric = self.metric("revenue")
        metric["from"] = "silver.orders as o"
        self.assertTrue(self.problems())

    def test_formula_must_parse(self):
        self.metric("revenue")["expression"] = "sum(o.total_order_value"
        self.assertTrue(any(p.startswith("metric revenue") for p in self.problems()))

    def test_filter_must_be_the_order_sets(self):
        self.metric("revenue")["filter"] = "o.has_items"
        self.assertTrue(any("filter differs from order_sets.sales_orders" in p for p in self.problems()))

    def test_unknown_breakdown(self):
        self.metric("revenue")["breakdowns"] = ["month", "weekday"]
        self.assertTrue(any("unknown breakdown 'weekday'" in p for p in self.problems()))

    def test_breakdown_of_the_wrong_grain(self):
        # seller_state exists at item grain only; revenue is at order grain.
        self.metric("revenue")["breakdowns"] = ["seller_state"]
        self.assertTrue(any("no order-grain form" in p for p in self.problems()))

    def test_dimension_column_must_exist(self):
        dimension = next(d for d in self.catalog["dimensions"] if d["id"] == "seller_state")
        dimension["item"]["expression"] = "s.seller_region"
        dimension["item"]["columns"]["gold.dim_seller"] = ["seller_key", "seller_region"]
        self.assertTrue(any("gold.dim_seller.seller_region" in p for p in self.problems()))

    def test_duplicate_metric_id(self):
        self.catalog["metrics"].append(copy.deepcopy(self.metric("revenue")))
        self.assertTrue(any("repeated" in p for p in self.problems()))

    def test_missing_field(self):
        del self.metric("revenue")["definition"]
        self.assertTrue(any("missing definition" in p for p in self.problems()))


class BuildingSql(unittest.TestCase):

    def setUp(self):
        self.catalog = load_catalog(FIXTURES / "catalog.yml")

    def test_metric_alone(self):
        metric = self.catalog["metrics"][0]
        self.assertEqual(
            metric_sql(metric),
            "select sum(o.total_order_value) as revenue from gold.obt_orders as o "
            "where o.order_status not in ('canceled', 'unavailable') and o.has_items",
        )

    def test_metric_by_dimension_with_join(self):
        metric = next(m for m in self.catalog["metrics"] if m["id"] == "item_revenue")
        dimension = next(d for d in self.catalog["dimensions"] if d["id"] == "seller_state")
        sql = metric_sql(metric, dimension)
        self.assertIn("inner join gold.dim_seller as s on f.seller_key = s.seller_key", sql)
        self.assertTrue(sql.endswith("group by 1"))
        self.assertEqual(
            referenced_columns(sql),
            {"gold.fct_order_items": {"item_total_value", "order_status", "seller_key"},
             "gold.dim_seller": {"seller_key", "seller_state"}},
        )

    def test_column_without_alias_is_an_error(self):
        with self.assertRaises(CatalogError):
            referenced_columns("select sum(total_order_value) from gold.obt_orders as o")


if __name__ == "__main__":
    unittest.main()
