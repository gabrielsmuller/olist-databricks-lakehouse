"""search_docs, on the small catalog and manifest in fixtures/."""

import unittest
from pathlib import Path

from agent.catalog import load_catalog, load_gold_models
from agent.docs_index import DocsIndex, tokenize

FIXTURES = Path(__file__).parent / "fixtures"


class Tokenizer(unittest.TestCase):

    def test_splits_identifiers_and_drops_stop_words(self):
        self.assertEqual(tokenize("What is the seller_state?"), ["seller", "state"])

    def test_plural_also_gives_singular(self):
        self.assertEqual(tokenize("late orders"), ["late", "orders", "order"])
        self.assertEqual(tokenize("class"), ["class"])


class Search(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.index = DocsIndex(
            load_catalog(FIXTURES / "catalog.yml"), load_gold_models(FIXTURES / "manifest.json")
        )

    def top(self, query):
        hits = self.index.search(query)
        return (hits[0].kind, hits[0].id) if hits else None

    def test_metric_by_name(self):
        self.assertEqual(self.top("total revenue"), ("metric", "revenue"))
        self.assertEqual(self.top("late delivery rate"), ("metric", "late_delivery_rate"))

    def test_metric_by_synonym(self):
        self.assertEqual(self.top("turnover"), ("metric", "revenue"))

    def test_dimension(self):
        self.assertEqual(self.top("by seller state"), ("dimension", "seller_state"))

    def test_column(self):
        # The metric that uses the column may rank above it (catalog entries
        # are weighted up); the column itself must be among the hits.
        ids = [doc.id for doc in self.index.search("has_delivery_measures")]
        self.assertIn("gold.obt_orders.has_delivery_measures", ids)
        self.assertEqual(self.top("seller_key version"), ("column", "gold.dim_seller.seller_key"))

    def test_catalog_entry_outranks_a_column_of_the_same_name(self):
        hits = [(doc.kind, doc.id) for doc in self.index.search("seller state")]
        self.assertLess(hits.index(("dimension", "seller_state")),
                        hits.index(("column", "gold.dim_seller.seller_state")))

    def test_what_gold_does_not_hold(self):
        self.assertEqual(self.top("profit margin"), ("not_available", "not_available"))

    def test_metric_text_carries_the_definition_and_the_sql(self):
        text = self.index.search("revenue")[0].text
        self.assertIn("METRIC revenue", text)
        self.assertIn("sum(o.total_order_value)", text)
        self.assertIn("o.order_status not in ('canceled', 'unavailable') and o.has_items", text)
        self.assertIn("Valid breakdowns", text)
        self.assertIn("Booked revenue", text)

    def test_no_match(self):
        self.assertEqual(self.index.search("zzzz qqqq"), [])
        self.assertEqual(self.index.search(""), [])

    def test_limit(self):
        self.assertLessEqual(len(self.index.search("order", limit=3)), 3)

    def test_only_gold_is_indexed(self):
        ids = {doc.id for doc in self.index.documents}
        self.assertIn("gold.obt_orders", ids)
        self.assertFalse(any("stg_olist" in doc_id or "silver" in doc_id for doc_id in ids))
        self.assertFalse(any("some_catalog" in doc.text or "ci_pr99" in doc.text
                             for doc in self.index.documents))

    def test_same_query_same_order(self):
        first = [doc.id for doc in self.index.search("order status")]
        self.assertEqual(first, [doc.id for doc in self.index.search("order status")])


class WholeCatalog(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.index = DocsIndex(
            load_catalog(FIXTURES / "catalog.yml"), load_gold_models(FIXTURES / "manifest.json")
        )

    def test_full_text_holds_every_metric_dimension_and_column(self):
        text = self.index.full_text()
        for expected in ("METRIC revenue", "METRIC late_delivery_rate", "DIMENSION seller_state",
                         "TABLE gold.obt_orders", "is_late (boolean)", "NOT AVAILABLE IN GOLD",
                         "CONVENTIONS"):
            self.assertIn(expected, text)

    def test_overview_names_but_does_not_define(self):
        text = self.index.overview()
        self.assertIn("revenue, late_delivery_rate, item_revenue", text)
        self.assertIn("gold.obt_orders", text)
        self.assertNotIn("sum(o.total_order_value)", text)


if __name__ == "__main__":
    unittest.main()
