"""Load the Olist CSVs into Delta tables in the bronze schema.

    python ingestion/load_bronze.py --through 2018-05         # first load
    python ingestion/load_bronze.py --from 2018-06 --through 2018-06   # land one more month
    python ingestion/load_bronze.py --through 2018-05 --dry-run        # show the plan only
    python ingestion/load_bronze.py --from 2018-06 --through 2018-06 --skip-dimensions --only orders
                                                                       # one table of the month

What it does, in order:

1. Reads the nine CSVs straight from the Kaggle zip (nothing is extracted to disk).
2. Cuts the four order-grain files (orders, items, payments, reviews) into one
   file per purchase month of the order.
3. Uploads the files to a Unity Catalog volume, the landing zone.
4. Runs COPY INTO on the SQL warehouse to append them to the bronze tables,
   adding _ingested_at and _source_file.
5. Compares the row count of every file in bronze with the count read locally.

Why slices: the dataset is a static export. Loaded in one go, an incremental
model would never see new rows and source freshness would never change. Landing
it month by month gives later phases real "new data arrived" events to handle.

Safe to re-run: files already loaded are skipped (see Lakehouse.copy_into).

If a run fails part-way, run the same command again before running dbt. The
tables are loaded one after another, so a failed run can leave orders landed
for a month whose items, payments or reviews are not there yet.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from olist_common import (
    DEFAULT_ZIP,
    MONTH_RE,
    SOURCE_TABLES,
    Lakehouse,
    read_csv_from_zip,
    safe_error,
    to_csv_bytes,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Upload the Olist CSVs to a volume and load them into bronze Delta tables."
    )
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP,
                        help="Path to the Kaggle zip (default: data/raw/archive.zip).")
    parser.add_argument("--from", dest="from_month", metavar="YYYY-MM",
                        help="First purchase month to load (default: the earliest in the data).")
    window = parser.add_mutually_exclusive_group(required=True)
    window.add_argument("--through", metavar="YYYY-MM",
                        help="Last purchase month to load, inclusive.")
    window.add_argument("--all-months", action="store_true",
                        help="Load every month. Leaves nothing to land later; see docs/BRONZE.md.")
    parser.add_argument("--skip-dimensions", action="store_true",
                        help="Only load the month slices, not the full-load tables.")
    parser.add_argument("--only", nargs="+", metavar="TABLE",
                        choices=[t.table for t in SOURCE_TABLES],
                        help="Load only these bronze tables (for example: --only orders). "
                             "Leaves the others for a later run; see the note in main().")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be uploaded and loaded; connect to nothing.")
    args = parser.parse_args()
    for value in (args.from_month, args.through):
        if value and not MONTH_RE.match(value):
            parser.error(f"{value!r} is not a month in YYYY-MM form.")
    if args.from_month and args.through and args.from_month > args.through:
        parser.error(f"--from {args.from_month} is after --through {args.through}.")
    return args


def build_files(zip_path: Path, from_month: str | None, through: str | None,
                skip_dimensions: bool) -> dict[str, tuple[list[str], dict[str, list[list[str]]]]]:
    """Decide which files to produce.

    Returns {table: (header, {file_name: rows})}.

    The purchase month comes from the orders file. Items, payments and reviews
    have no purchase date of their own, so each row follows its order: a review
    written in July for an order bought in May belongs to the 2018-05 slice.
    Slicing by the parent order means that once a run has FINISHED, every
    landed month is complete (no order without its items), which is what lets
    relationship tests hold on bronze at any cutoff. It is not true while a run
    is in progress or after one failed: the four tables are loaded by four
    separate statements, each with its own _ingested_at.

    The month is the first seven characters of order_purchase_timestamp, taken
    as text exactly as it appears in the file. No time zone is applied.
    """
    header, orders = read_csv_from_zip(zip_path, "olist_orders_dataset.csv")
    id_col = header.index("order_id")
    ts_col = header.index("order_purchase_timestamp")
    # "2018-05-17 10:32:11" -> "2018-05". Plain text slicing: bronze does no parsing.
    month_of_order = {row[id_col]: row[ts_col][:7] for row in orders}

    bad = sorted({m for m in month_of_order.values() if not MONTH_RE.match(m)})
    if bad:
        sys.exit(f"Orders with an unreadable purchase month: {bad[:5]}")

    # Refuse a window that cannot be right, instead of quietly loading
    # everything (a --through far in the future) or nothing (a typo).
    first, last = min(month_of_order.values()), max(month_of_order.values())
    for label, value in (("--from", from_month), ("--through", through)):
        if value is not None and not first <= value <= last:
            sys.exit(f"{label} {value} is outside the data, which runs from {first} to {last}.")

    def wanted(month: str) -> bool:
        # YYYY-MM strings sort the same way the months do, so text comparison works.
        return (from_month is None or month >= from_month) and (through is None or month <= through)

    plan: dict[str, tuple[list[str], dict[str, list[list[str]]]]] = {}
    for source in SOURCE_TABLES:
        if not source.by_month:
            if skip_dimensions:
                continue
            columns, rows = read_csv_from_zip(zip_path, source.csv_name)
            plan[source.table] = (columns, {f"{source.table}.csv": rows})
            continue

        columns, rows = (header, orders) if source.table == "orders" else \
            read_csv_from_zip(zip_path, source.csv_name)
        order_col = columns.index("order_id")
        by_month: dict[str, list[list[str]]] = defaultdict(list)
        orphans = 0
        for row in rows:
            month = month_of_order.get(row[order_col])
            if month is None:
                orphans += 1          # a row whose order is not in the orders file
            elif wanted(month):
                by_month[month].append(row)
        if orphans:
            # Not expected in this dataset (checked: zero). Fail loudly instead
            # of dropping rows without a trace.
            sys.exit(f"{source.csv_name}: {orphans} rows point to an unknown order_id.")
        plan[source.table] = (
            columns,
            {f"{source.table}_{month}.csv": by_month[month] for month in sorted(by_month)},
        )
    return plan


def main() -> int:
    args = parse_args()
    if not args.zip.exists():
        sys.exit(f"Zip not found: {args.zip}. See docs/SETUP.md step 6.")

    through = None if args.all_months else args.through
    plan = build_files(args.zip, args.from_month, through, args.skip_dimensions)

    # --only: keep part of the plan. It exists to land a month in stages, the
    # way a real feed misbehaves: the orders file today, the payments file
    # tomorrow. Phase 5b used it to prove that the incremental fact copes with
    # a month that arrives in pieces (docs/INCREMENTAL.md). The files and
    # their names are the same ones a complete run produces, so running the
    # command again without --only loads what is missing and skips what is
    # there. Until then bronze holds an incomplete month.
    #
    # In the order a complete run uses (orders first) that is the state an
    # interrupted run leaves behind. `--only order_items` BEFORE the month's
    # orders is a state no interrupted run can produce: items whose order is
    # not in bronze. Nothing wrong gets stored (in `dbt build` the bronze
    # relationships test fails and the fact is skipped; in a bare `dbt run`
    # the missing purchase date is a null in a not-null column and Delta
    # rejects the merge), but tests/bronze__order_months_are_complete.sql
    # does not report it, because it starts from the months that have an
    # orders file. Land the orders first.
    if args.only:
        plan = {table: files for table, files in plan.items() if table in args.only}
        if not plan:
            sys.exit(f"--only {' '.join(args.only)} leaves nothing to load "
                     "(--skip-dimensions removes the full-load tables).")

    print(f"{'table':<36}{'files':>6}{'rows':>10}")
    for table, (_, files) in plan.items():
        print(f"{table:<36}{len(files):>6}{sum(len(r) for r in files.values()):>10}")
    if args.dry_run:
        print("Dry run: nothing uploaded, nothing loaded.")
        return 0

    try:
        lake = Lakehouse()
        lake.ensure_schema_and_volume()
        problems = 0
        print(f"\n{'table':<36}{'uploaded':>9}{'inserted':>10}{'check':>8}")
        for source in SOURCE_TABLES:
            if source.table not in plan:
                continue
            columns, files = plan[source.table]
            if not files:
                continue
            uploaded = sum(
                lake.upload(source.table, name, to_csv_bytes(columns, rows))
                for name, rows in files.items()
            )
            lake.ensure_table(source, columns)
            inserted = lake.copy_into(source, columns, list(files))

            # Reconcile: every file of this run must be in bronze with exactly
            # the number of rows read locally. This catches a CSV option that
            # splits or merges records, and a COPY that skipped a file.
            in_bronze = lake.rows_per_file(source.table)
            wrong = {n: (len(r), in_bronze.get(n, 0)) for n, r in files.items()
                     if in_bronze.get(n, 0) != len(r)}
            problems += len(wrong)
            print(f"{source.table:<36}{uploaded:>9}{inserted:>10}{'ok' if not wrong else 'FAIL':>8}",
                  flush=True)
            for name, (expected, found) in wrong.items():
                print(f"    {name}: expected {expected} rows, bronze has {found}")
        lake.close()
    except Exception as error:  # noqa: BLE001 - print a safe message, then fail
        print(f"Load failed. {safe_error(error)}", file=sys.stderr)
        print("Bronze may be partly loaded. Run the same command again before running dbt.",
              file=sys.stderr)
        return 1

    if problems:
        print(f"{problems} file(s) do not match their source row count.", file=sys.stderr)
        return 1
    print("All loaded files match their source row counts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
