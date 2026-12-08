"""Unit tests for the decision the landing task makes. No Databricks needed.

    python -m unittest discover -s ingestion -p "test_*.py"

The part of land_next_month.py that talks to Spark and to the volumes can
only run inside a job. The part that DECIDES (is bronze sound, which month
is next) is a plain function of two dictionaries, and that is what is
tested here, case by case.
"""

import unittest

from land_next_month import check_and_choose

MANIFEST = {"months": {
    "2018-07": {
        "orders": {"file": "orders_2018-07.csv", "rows": 10, "bytes": 1},
        "order_items": {"file": "order_items_2018-07.csv", "rows": 12, "bytes": 1},
    },
    "2018-08": {
        "orders": {"file": "orders_2018-08.csv", "rows": 20, "bytes": 1},
        "order_items": {"file": "order_items_2018-08.csv", "rows": 25, "bytes": 1},
    },
    # A month with no items file at all, like 2018-10 in the real data.
    "2018-10": {
        "orders": {"file": "orders_2018-10.csv", "rows": 4, "bytes": 1},
    },
}}

# Files of months that were never staged (landed from the PC long ago).
OLDER = {"orders": {"orders_2018-06.csv": 99}, "order_items": {"order_items_2018-06.csv": 120}}


def bronze(**files_by_table):
    """OLDER plus the given {table: {file: rows}}."""
    result = {table: dict(files) for table, files in OLDER.items()}
    for table, files in files_by_table.items():
        result.setdefault(table, {}).update(files)
    return result


class CheckAndChoose(unittest.TestCase):

    def test_nothing_landed_picks_the_earliest_month(self):
        self.assertEqual(check_and_choose(MANIFEST, bronze()),
                         ([], ["2018-07", "2018-08", "2018-10"]))

    def test_empty_bronze_tables_are_handled(self):
        self.assertEqual(check_and_choose(MANIFEST, {})[1][0], "2018-07")

    def test_half_landed_month_is_picked_again(self):
        # The run failed after orders, before items: same month, not the next.
        state = bronze(orders={"orders_2018-07.csv": 10})
        self.assertEqual(check_and_choose(MANIFEST, state),
                         ([], ["2018-07", "2018-08", "2018-10"]))

    def test_complete_month_moves_on(self):
        state = bronze(orders={"orders_2018-07.csv": 10},
                       order_items={"order_items_2018-07.csv": 12})
        self.assertEqual(check_and_choose(MANIFEST, state), ([], ["2018-08", "2018-10"]))

    def test_everything_landed_leaves_nothing(self):
        state = bronze(
            orders={"orders_2018-07.csv": 10, "orders_2018-08.csv": 20, "orders_2018-10.csv": 4},
            order_items={"order_items_2018-07.csv": 12, "order_items_2018-08.csv": 25},
        )
        self.assertEqual(check_and_choose(MANIFEST, state), ([], []))

    def test_under_count_is_reported_and_not_forgotten(self):
        # The file name is in bronze, so the month is not "pending" because
        # of it. The mismatch is what must stop the run, now and on a retry.
        state = bronze(orders={"orders_2018-07.csv": 10},
                       order_items={"order_items_2018-07.csv": 11})
        mismatches, pending = check_and_choose(MANIFEST, state)
        self.assertEqual(len(mismatches), 1)
        self.assertIn("order_items_2018-07.csv", mismatches[0])
        self.assertIn("11", mismatches[0])
        self.assertEqual(pending, ["2018-08", "2018-10"])

    def test_over_count_is_reported_too(self):
        state = bronze(orders={"orders_2018-07.csv": 20})
        self.assertEqual(len(check_and_choose(MANIFEST, state)[0]), 1)

    def test_mismatch_in_a_month_that_is_complete_is_still_reported(self):
        # Everything is landed, one old file is wrong: "nothing to land"
        # must not hide it.
        state = bronze(
            orders={"orders_2018-07.csv": 10, "orders_2018-08.csv": 19, "orders_2018-10.csv": 4},
            order_items={"order_items_2018-07.csv": 12, "order_items_2018-08.csv": 25},
        )
        mismatches, pending = check_and_choose(MANIFEST, state)
        self.assertEqual(pending, [])
        self.assertEqual(len(mismatches), 1)

    def test_files_outside_the_manifest_are_ignored(self):
        # 2018-06 is in bronze and not in the manifest: none of this task's business.
        self.assertEqual(check_and_choose(MANIFEST, bronze())[0], [])


if __name__ == "__main__":
    unittest.main()
