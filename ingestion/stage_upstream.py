"""Put the held-back order months into the workspace, where the scheduled job can reach them.

    python ingestion/stage_upstream.py --from 2018-07            # stage 2018-07 to the end
    python ingestion/stage_upstream.py --from 2018-07 --dry-run  # show the plan only

Why this exists. The scheduled job (jobs/olist_pipeline.yml) runs inside
Databricks and cannot read a zip on your PC. Free Edition also cannot download
the dataset itself. So the months that have not landed yet are uploaded ONCE,
from here, into a second volume, `bronze.upstream`. Think of it as the outbox
of the source system: files that exist but have not been delivered. Each run
of the job then delivers one month: it copies that month's files from
`upstream` into `landing` and loads them (ingestion/land_next_month.py).

Staging loads nothing. No bronze table changes, no warehouse is started, and
it can be repeated: a file already staged with the same size is skipped.

--from must be the month right after the last one in bronze. The job lands
whatever is staged, oldest first, and knows nothing of months that were never
staged: with bronze through 2018-05, `--from 2018-07` would leave June out
for good and nothing downstream would complain. So the script refuses to
stage from a month whose predecessor is neither landed nor already staged.

What is written:

    /Volumes/<catalog>/bronze/upstream/<table>/<table>_<YYYY-MM>.csv
    /Volumes/<catalog>/bronze/upstream/manifest.json

The files are produced by the same code as load_bronze.py (build_files and
to_csv_bytes), so their names and bytes are exactly what the local loader
would upload. That matters: landing files are write-once, and a month landed
by the job must look identical to the same month landed from this PC.

The manifest lists, per month and table, the file name, its size and its
number of rows. The job needs the row count to check a load, and cannot work
it out by counting lines: review comments contain line breaks, so one record
can span several lines. It also tells the job which tables a month has at all
(2018-10 has orders, payments and reviews but no items).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from load_bronze import build_files
from olist_common import (
    DEFAULT_ZIP,
    MONTH_RE,
    SOURCE_TABLES,
    UPSTREAM_MANIFEST,
    Lakehouse,
    read_csv_from_zip,
    safe_error,
    to_csv_bytes,
)


def previous_month(all_months: list[str], from_month: str) -> str | None:
    """The month of the data that comes right before from_month, if any.

    "Right before" is in terms of the months that EXIST in the data, not of
    the calendar: the dataset has no orders in 2016-11, so the month before
    2016-12 is 2016-10. None when from_month is the first month.
    """
    earlier = [month for month in all_months if month < from_month]
    return max(earlier) if earlier else None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Upload the order months that have not landed yet to the upstream volume."
    )
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP,
                        help="Path to the Kaggle zip (default: data/raw/archive.zip).")
    parser.add_argument("--from", dest="from_month", metavar="YYYY-MM", required=True,
                        help="First purchase month to stage; everything from it to the end "
                             "of the data is staged.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be uploaded; connect to nothing.")
    args = parser.parse_args()
    if not MONTH_RE.match(args.from_month):
        parser.error(f"{args.from_month!r} is not a month in YYYY-MM form.")
    return args


def main() -> int:
    args = parse_args()
    if not args.zip.exists():
        sys.exit(f"Zip not found: {args.zip}. See docs/SETUP.md step 6.")

    # {table: (header, {file_name: rows})}, month tables only.
    plan = build_files(args.zip, args.from_month, None, skip_dimensions=True)

    # Re-arrange by month: {month: {table: (file_name, header, rows)}}.
    months: dict[str, dict[str, tuple[str, list[str], list[list[str]]]]] = {}
    for table, (header, files) in plan.items():
        for file_name, rows in files.items():
            month = file_name[len(table) + 1:-len(".csv")]
            months.setdefault(month, {})[table] = (file_name, header, rows)

    print(f"{'month':<10}{'table':<18}{'rows':>8}")
    for month in sorted(months):
        for table, (_, _, rows) in months[month].items():
            print(f"{month:<10}{table:<18}{len(rows):>8}")
    if args.dry_run:
        print("Dry run: nothing uploaded.")
        return 0

    try:
        lake = Lakehouse()

        # Refuse a month that has already landed. Staging it again would be
        # harmless (the job would find every file loaded and move on), but it
        # almost certainly means --from is a typo.
        for month in sorted(months):
            for table, (file_name, _, _) in months[month].items():
                if lake.file_exists(f"{lake.landing_dir(table)}/{file_name}"):
                    sys.exit(f"{file_name} is already in the landing volume: {month} has "
                             "landed (at least in part). Stage from a later month.")

        lake.ensure_upstream_volume()
        base = lake.upstream_dir()

        # Keep what an earlier staging run recorded for other months.
        existing = lake.read_file(f"{base}/{UPSTREAM_MANIFEST}")
        manifest = json.loads(existing) if existing else {"months": {}}

        # Refuse a gap: the month before --from must be in bronze's landing
        # volume or already staged. Otherwise it would never be landed.
        header, orders = read_csv_from_zip(args.zip, "olist_orders_dataset.csv")
        ts_col = header.index("order_purchase_timestamp")
        before = previous_month(sorted({row[ts_col][:7] for row in orders}), args.from_month)
        if (before is not None and before not in manifest["months"]
                and not lake.file_exists(f"{lake.landing_dir('orders')}/orders_{before}.csv")):
            sys.exit(f"{before} is neither landed nor staged, so staging from "
                     f"{args.from_month} would skip it for good. Stage from {before} or "
                     "earlier: the month right after the last one in bronze.")

        uploaded = 0
        for month in sorted(months):
            entry = {}
            # SOURCE_TABLES order = load order: orders before what hangs off them.
            for source in SOURCE_TABLES:
                if source.table not in months[month]:
                    continue
                file_name, header, rows = months[month][source.table]
                content = to_csv_bytes(header, rows)
                uploaded += lake.upload_to(
                    f"{base}/{source.table}/{file_name}", f"upstream/{source.table}/{file_name}",
                    content,
                )
                entry[source.table] = {"file": file_name, "rows": len(rows), "bytes": len(content)}
            manifest["months"][month] = entry

        # The manifest goes last: the job only sees a month once all its files are there.
        lake.write_file(
            f"{base}/{UPSTREAM_MANIFEST}",
            json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"),
        )
        lake.close()
    except Exception as error:  # noqa: BLE001 - print a safe message, then fail
        print(f"Staging failed. {safe_error(error)}", file=sys.stderr)
        print("Nothing was loaded into bronze. Run the same command again.", file=sys.stderr)
        return 1

    print(f"{uploaded} file(s) uploaded; manifest lists {sorted(manifest['months'])}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
