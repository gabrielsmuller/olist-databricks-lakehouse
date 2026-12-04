"""Simulate sellers and products changing over time, as a later batch.

    python ingestion/simulate_changes.py --batch 1 --dry-run
    python ingestion/simulate_changes.py --batch 1

Why this exists: the Olist export has exactly one version of every seller and
product, so a slowly changing dimension (SCD2) snapshot would have no history
to record. This script invents a small, plausible batch of changes:

* a few sellers "move": zip prefix, city and state are replaced by those of
  another real seller, so the new address is a consistent, existing place;
* a few products are "re-categorised" into another category that exists in
  the data.

The changed rows are complete rows (every column), uploaded as a new file and
appended to bronze.sellers / bronze.products with COPY INTO. Bronze is
append-only, so afterwards those ids have two rows: the original and the
newer one, told apart by _ingested_at and _source_file. Picking the latest row
per id is the staging layer's job (Phase 3). The type 2 dimensions read every
row and need a business date for each batch: after applying a batch, add its
row to seeds/change_batches.csv (a dbt test fails until you do). The dbt
snapshots record a change only if it lands between two snapshot runs:
snapshot, apply a batch, snapshot again.

The data is SYNTHETIC from this point on: these changes never happened at
Olist. docs/BRONZE.md says so too.

Each batch number always produces the same changes (the random generator is
seeded with it), so a batch can be re-run safely, and COPY INTO skips a batch
file it has already loaded. Batches build on each other: batch 2 starts from
the state batch 1 left, so a seller can move twice.
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from olist_common import (
    DEFAULT_ZIP,
    TABLES_BY_NAME,
    Lakehouse,
    read_csv_from_zip,
    safe_error,
    to_csv_bytes,
)

SELLERS_PER_BATCH = 20
PRODUCTS_PER_BATCH = 30


def changes_for_batch(zip_path: Path, batch: int) -> dict[str, tuple[list[str], list[list[str]]]]:
    """Return {table: (header, changed_rows)} for one batch number.

    Batches 1..batch are replayed in order from the original files, so the
    result depends only on the zip and the batch number, never on what is in
    the warehouse. Only the rows changed by the requested batch are returned.
    """
    seller_cols, sellers = read_csv_from_zip(zip_path, TABLES_BY_NAME["sellers"].csv_name)
    product_cols, products = read_csv_from_zip(zip_path, TABLES_BY_NAME["products"].csv_name)

    s_zip, s_city, s_state = (seller_cols.index(c) for c in
                              ("seller_zip_code_prefix", "seller_city", "seller_state"))
    p_cat = product_cols.index("product_category_name")
    categories = sorted({row[p_cat] for row in products if row[p_cat]})

    changed_sellers: list[list[str]] = []
    changed_products: list[list[str]] = []
    for number in range(1, batch + 1):
        rng = random.Random(f"olist-changes-{number}")   # same batch, same changes
        changed_sellers, changed_products = [], []

        for index in rng.sample(range(len(sellers)), SELLERS_PER_BATCH):
            row = sellers[index]
            # Borrow the address of a seller in a different city.
            other = rng.choice([s for s in sellers if s[s_city] != row[s_city]])
            row[s_zip], row[s_city], row[s_state] = other[s_zip], other[s_city], other[s_state]
            changed_sellers.append(list(row))

        for index in rng.sample(range(len(products)), PRODUCTS_PER_BATCH):
            row = products[index]
            row[p_cat] = rng.choice([c for c in categories if c != row[p_cat]])
            changed_products.append(list(row))

    return {
        "sellers": (seller_cols, changed_sellers),
        "products": (product_cols, changed_products),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Append a synthetic batch of seller and product changes to bronze."
    )
    parser.add_argument("--batch", type=int, required=True,
                        help="Batch number, starting at 1. Apply them in order.")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP)
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the changes; connect to nothing.")
    args = parser.parse_args()
    if args.batch < 1:
        parser.error("--batch starts at 1.")
    if not args.zip.exists():
        sys.exit(f"Zip not found: {args.zip}. See docs/SETUP.md step 6.")

    changes = changes_for_batch(args.zip, args.batch)
    for table, (columns, rows) in changes.items():
        print(f"{table}: {len(rows)} changed rows in batch {args.batch}")
        if args.dry_run:
            for row in rows[:3]:
                print("   ", dict(zip(columns[:5], row[:5])))
    if args.dry_run:
        print("Dry run: nothing uploaded, nothing loaded.")
        return 0

    try:
        lake = Lakehouse()

        # Batches build on each other, so they must land in order. Check
        # before uploading anything: applying batch 3 without batch 2 would
        # put a state into bronze that skips a step of the history.
        for table in changes:
            if not lake.table_exists(table):
                sys.exit(f"bronze.{table} does not exist yet. Run ingestion/load_bronze.py first.")
            if args.batch > 1:
                previous = f"{table}_changes_batch_{args.batch - 1:03d}.csv"
                if previous not in lake.rows_per_file(table):
                    sys.exit(f"Batch {args.batch - 1} has not been applied to bronze.{table} "
                             f"({previous} is not loaded). Apply the batches in order.")

        for table, (columns, rows) in changes.items():
            # A new file name per batch: COPY INTO tracks files by name, so a
            # new batch must be a new file to be loaded.
            file_name = f"{table}_changes_batch_{args.batch:03d}.csv"
            lake.upload(table, file_name, to_csv_bytes(columns, rows))
            inserted = lake.copy_into(TABLES_BY_NAME[table], columns, [file_name])
            in_bronze = lake.rows_per_file(table).get(file_name, 0)
            status = "ok" if in_bronze == len(rows) else "FAIL"
            print(f"{table}: inserted {inserted}, bronze has {in_bronze} rows from "
                  f"{file_name} ({status})")
            if status != "ok":
                return 1
        lake.close()
    except Exception as error:  # noqa: BLE001 - print a safe message, then fail
        print(f"Change batch failed. {safe_error(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
