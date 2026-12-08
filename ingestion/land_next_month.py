"""Land the next held-back order month. Runs INSIDE a Databricks job, not on a PC.

It is the first task of the scheduled job (jobs/olist_pipeline.yml):

    land_next_month.py --catalog <catalog> --mode next

What "the next month" means. ingestion/stage_upstream.py has put the months
that have not landed yet into the volume `bronze.upstream`, with a manifest
that lists each month's files and row counts. This script compares that list
with what bronze already holds (the file names in `_source_file`) and takes
the EARLIEST month that still has a file missing from bronze. It copies that
month's files into the landing volume and loads them with the same COPY INTO
statement the local loader uses.

There is no stored "last month landed" anywhere. The answer is worked out
from bronze itself on every run, and that is what makes the task safe to
repeat:

  * a run that failed after loading orders but before items: the month still
    has files missing, so the next run picks the SAME month and finishes it.
    Nothing is skipped;
  * a file that is already in bronze is not loaded again. That is checked
    twice: this script leaves such a file alone, and COPY INTO itself keeps a
    list of the file paths it has loaded into a table and skips them;
  * when every staged month is in bronze, the script says so and ends
    successfully, and the job goes on to `dbt build` with nothing new.

One month per run, always: the point of the schedule is that data arrives
over time.

Modes (the job parameter `land`):

    next    land the next month (the default, used by the schedule)
    plan    print what `next` would do; change nothing
    none    do nothing: the run only builds

Why it does not need a token. A job task gets a ready Spark session that is
already signed in as the job's owner, and volumes appear as ordinary folders
under /Volumes. So the script only uses `spark.sql` and file copies; no
credential is stored in the job, the repository or anywhere else.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys

# The job checks the repository out and runs this file from it. Make sure the
# folder this file is in can be imported from, wherever the working directory is.
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
except NameError:  # __file__ is not defined in some ways of running a file
    sys.path.insert(0, os.path.join(os.getcwd(), "ingestion"))

from olist_common import (  # noqa: E402 - must follow the sys.path line above
    BRONZE_SCHEMA,
    IDENTIFIER_RE,
    LANDING_VOLUME,
    SOURCE_TABLES,
    UPSTREAM_MANIFEST,
    UPSTREAM_VOLUME,
    copy_into_statement,
)

# Load order: orders first, then what hangs off them. An interrupted run then
# leaves "orders without items", a state the models and tests handle
# (docs/INCREMENTAL.md), never "items without their order".
MONTH_TABLES = [source.table for source in SOURCE_TABLES if source.by_month]


def pending_months(manifest: dict, loaded: dict[str, set[str]]) -> list[str]:
    """Staged months with at least one file that is not in bronze yet, earliest first."""
    return sorted(
        month for month, tables in manifest["months"].items()
        if any(entry["file"] not in loaded.get(table, set()) for table, entry in tables.items())
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Land the next staged order month into bronze.")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--mode", choices=["next", "plan", "none"], default="next")
    args = parser.parse_args()
    if not IDENTIFIER_RE.match(args.catalog):
        sys.exit("--catalog must be a plain identifier (letters, digits, _).")

    if args.mode == "none":
        print("Mode none: nothing landed. This run only builds.")
        return 0

    # Imported here so the functions above can be imported and tested on a
    # machine without Spark.
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()

    schema = f"{args.catalog}.{BRONZE_SCHEMA}"
    upstream = f"/Volumes/{args.catalog}/{BRONZE_SCHEMA}/{UPSTREAM_VOLUME}"
    landing = f"/Volumes/{args.catalog}/{BRONZE_SCHEMA}/{LANDING_VOLUME}"

    manifest_path = f"{upstream}/{UPSTREAM_MANIFEST}"
    if not os.path.exists(manifest_path):
        print(f"No manifest at {manifest_path}: nothing has been staged "
              "(ingestion/stage_upstream.py). Nothing to land.")
        return 0
    with open(manifest_path, encoding="utf-8") as handle:
        manifest = json.load(handle)

    def rows_per_file(table: str) -> dict[str, int]:
        result = spark.sql(
            f"select regexp_extract(_source_file, '[^/]+$', 0) as file_name, count(*) as n "
            f"from {schema}.{table} group by 1"
        ).collect()
        return {row["file_name"]: int(row["n"]) for row in result}

    in_bronze = {table: rows_per_file(table) for table in MONTH_TABLES}
    pending = pending_months(manifest, {t: set(files) for t, files in in_bronze.items()})
    if not pending:
        print(f"Every staged month is in bronze ({sorted(manifest['months'])}). Nothing to land.")
        return 0

    month = pending[0]
    tables = manifest["months"][month]
    print(f"Next month to land: {month}. Still waiting after it: {pending[1:] or 'none'}.")
    print(f"{'table':<18}{'file':<34}{'rows':>8}  state")
    for table in MONTH_TABLES:
        if table in tables:
            entry = tables[table]
            state = "already in bronze" if entry["file"] in in_bronze[table] else "to load"
            print(f"{table:<18}{entry['file']:<34}{entry['rows']:>8}  {state}")
        else:
            print(f"{table:<18}{'(no file for this month)':<34}{'':>8}")
    if args.mode == "plan":
        print("Mode plan: nothing copied, nothing loaded.")
        return 0

    problems = 0
    for table in MONTH_TABLES:
        if table not in tables:
            continue
        entry = tables[table]
        name, expected = entry["file"], int(entry["rows"])
        source_path = f"{upstream}/{table}/{name}"
        target_path = f"{landing}/{table}/{name}"

        if name not in in_bronze[table]:
            if os.path.getsize(source_path) != int(entry["bytes"]):
                sys.exit(f"{source_path} is {os.path.getsize(source_path)} bytes; the manifest "
                         f"says {entry['bytes']}. Stage the month again.")

            # Copy upstream -> landing. A file of the right size is already
            # there if an earlier run copied it and then failed. A file of
            # another size can only be a copy that was cut short: bronze has
            # no row from it (checked just above), so COPY INTO has never
            # read it and replacing it is safe.
            if not (os.path.exists(target_path)
                    and os.path.getsize(target_path) == int(entry["bytes"])):
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                shutil.copyfile(source_path, target_path)
            # Check the copy BEFORE loading it. COPY INTO marks a path as
            # loaded once it has read it; a short file loaded now could never
            # be loaded again in full.
            if os.path.getsize(target_path) != int(entry["bytes"]):
                sys.exit(f"{target_path} is {os.path.getsize(target_path)} bytes after the "
                         f"copy; the manifest says {entry['bytes']}. Nothing was loaded from "
                         "it. Start the job again.")

            with open(source_path, encoding="utf-8", newline="") as handle:
                columns = next(csv.reader(handle))
            result = spark.sql(
                copy_into_statement(f"{schema}.{table}", columns, f"{landing}/{table}", [name])
            ).collect()
            inserted = int(result[0]["num_inserted_rows"])
        else:
            inserted = 0

        # Reconcile, whether loaded now or by an earlier run: the file must
        # be in bronze with exactly the rows the manifest counted.
        found = rows_per_file(table).get(name, 0)
        ok = found == expected
        problems += not ok
        print(f"{table:<18}inserted {inserted:>7}, in bronze {found:>7}, "
              f"expected {expected:>7}  {'ok' if ok else 'FAIL'}")

    if problems:
        print(f"{problems} file(s) of {month} do not match the manifest. The build will not run.",
              file=sys.stderr)
        return 1
    print(f"{month} landed.")
    return 0


if __name__ == "__main__":
    # Exit only on failure. A Databricks Python task runs the file inside
    # IPython, where even `sys.exit(0)` surfaces as a SystemExit exception
    # and the task is marked FAILED (seen on the first run of this job).
    # Ending normally is what counts as success there.
    exit_code = main()
    if exit_code:
        sys.exit(exit_code)
