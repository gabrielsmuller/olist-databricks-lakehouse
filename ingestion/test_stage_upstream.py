"""Unit tests for the gap check of stage_upstream.py. No Databricks needed.

    python -m unittest discover -s ingestion -p "test_*.py"

Only the pure part is tested here: which month comes right before --from.
The two look-ups that use it (is that month in the landing volume, is it in
the manifest) need a workspace.
"""

import unittest

from stage_upstream import previous_month

# The shape of the real data: no orders in 2016-11.
MONTHS = ["2016-09", "2016-10", "2016-12", "2017-01", "2018-06", "2018-07", "2018-08"]


class PreviousMonth(unittest.TestCase):

    def test_the_month_before(self):
        self.assertEqual(previous_month(MONTHS, "2018-07"), "2018-06")

    def test_a_missing_calendar_month_is_stepped_over(self):
        self.assertEqual(previous_month(MONTHS, "2016-12"), "2016-10")

    def test_the_first_month_has_none(self):
        self.assertIsNone(previous_month(MONTHS, "2016-09"))

    def test_order_of_the_list_does_not_matter(self):
        self.assertEqual(previous_month(list(reversed(MONTHS)), "2018-08"), "2018-07")


if __name__ == "__main__":
    unittest.main()
