"""Shared pieces for the bronze ingestion scripts.

Everything that talks to Databricks lives here, so the two scripts
(load_bronze.py and simulate_changes.py) only describe *what* to load.

Two different Databricks interfaces are used, because each does one job well:

* The Files API (through the Databricks SDK) copies bytes from this machine
  into a Unity Catalog volume. A volume is a governed folder for files: it
  sits in the catalog > schema hierarchy next to tables, but holds raw files
  instead of rows.
* The SQL warehouse (through the Databricks SQL connector, the same driver
  dbt uses) runs the statements that turn those files into Delta tables.

Credentials come only from environment variables (see .env.example). Nothing
here reads a file with secrets in it, and no value is ever printed.
"""

from __future__ import annotations

import csv
import io
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

# Default location of the Kaggle download, relative to the repo root.
DEFAULT_ZIP = Path(__file__).resolve().parent.parent / "data" / "raw" / "archive.zip"

BRONZE_SCHEMA = "bronze"
LANDING_VOLUME = "landing"

# Columns added to every bronze table by the loader.
METADATA_COLUMNS = ("_ingested_at", "_source_file")


@dataclass(frozen=True)
class SourceTable:
    """One CSV in the Kaggle zip and the bronze table it becomes."""

    table: str          # bronze table name
    csv_name: str       # file name inside the zip
    comment: str        # stored as the table comment in Unity Catalog
    by_month: bool      # True: sliced by the order's purchase month


# The order of this list is the load order. It does not matter to Delta (bronze
# has no foreign keys), but it reads naturally: reference data first.
SOURCE_TABLES = [
    SourceTable(
        "customers", "olist_customers_dataset.csv",
        "Raw Olist customers. One row per ORDER (customer_id), not per person.", False),
    SourceTable(
        "sellers", "olist_sellers_dataset.csv",
        "Raw Olist sellers. Append-only: a seller appears again when a change batch lands.",
        False),
    SourceTable(
        "products", "olist_products_dataset.csv",
        "Raw Olist products. Append-only: a product appears again when a change batch lands.",
        False),
    SourceTable(
        "geolocation", "olist_geolocation_dataset.csv",
        "Raw Olist geolocation points. Many rows per zip code prefix.", False),
    SourceTable(
        "product_category_name_translation", "product_category_name_translation.csv",
        "Raw Portuguese to English product category names.", False),
    SourceTable(
        "orders", "olist_orders_dataset.csv",
        "Raw Olist orders, landed one purchase month at a time.", True),
    SourceTable(
        "order_items", "olist_order_items_dataset.csv",
        "Raw Olist order items, landed with their order's purchase month.", True),
    SourceTable(
        "order_payments", "olist_order_payments_dataset.csv",
        "Raw Olist order payments, landed with their order's purchase month.", True),
    SourceTable(
        "order_reviews", "olist_order_reviews_dataset.csv",
        "Raw Olist order reviews, landed with their order's purchase month.", True),
]
TABLES_BY_NAME = {t.table: t for t in SOURCE_TABLES}

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# --------------------------------------------------------------------------
# Reading the zip
# --------------------------------------------------------------------------

def read_csv_from_zip(zip_path: Path, csv_name: str) -> tuple[list[str], list[list[str]]]:
    """Return (header, rows) for one CSV inside the zip.

    Python's csv module is used, not line splitting, because review comments
    contain line breaks inside quoted fields: one record can span several
    lines. "utf-8-sig" drops a byte-order mark if the file starts with one (the
    category translation file does; the other eight do not). Left in, it would
    become part of the first column's name.
    """
    with zipfile.ZipFile(zip_path) as archive, archive.open(csv_name) as raw:
        reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        header = next(reader)
        return header, list(reader)


def to_csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    """Serialise rows as UTF-8 CSV with one fixed dialect.

    Every file is re-written this way before upload so the warehouse can read
    all of them with the same options: comma separated, fields quoted only
    when needed, a quote inside a field written as two quotes. Values are not
    changed; only the packaging is.
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


# --------------------------------------------------------------------------
# Connection
# --------------------------------------------------------------------------

def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(
            f"Environment variable {name} is not set. "
            "Load them first with:  . .\\scripts\\load-env.ps1"
        )
    return value


def safe_error(error: Exception) -> str:
    """Error text that is safe to print.

    The Databricks SDK appends its whole configuration (workspace host,
    account id, workspace id) to error messages. That must not end up in a
    terminal log someone pastes into an issue, so it is cut off here.
    """
    text = re.split(r"\.?\s*Config:", str(error), maxsplit=1)[0]
    text = text.replace(os.environ.get("DATABRICKS_HOST", "\0"), "<host>")
    return f"{type(error).__name__}: {text.strip()[:600]}"


def sql_text(value: str) -> str:
    """Escape a Python string for use inside a single-quoted SQL literal."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


class LandingFileConflict(Exception):
    """A file with this name but different content is already in the volume."""


class Lakehouse:
    """A thin wrapper: upload files to the landing volume, run SQL."""

    def __init__(self) -> None:
        # Imported here so `--dry-run` and `--help` work without a connection.
        from databricks import sql
        from databricks.sdk import WorkspaceClient

        host = require_env("DATABRICKS_HOST")
        token = require_env("DATABRICKS_TOKEN")
        http_path = require_env("DATABRICKS_HTTP_PATH")
        self.catalog = require_env("DATABRICKS_CATALOG")
        if not IDENTIFIER_RE.match(self.catalog):
            sys.exit("DATABRICKS_CATALOG must be a plain identifier (letters, digits, _).")

        # auth_type="pat" makes the SDK use exactly this token and ignore any
        # other credentials it might find on the machine.
        self._files = WorkspaceClient(host=f"https://{host}", token=token, auth_type="pat").files
        self._connection = sql.connect(
            server_hostname=host, http_path=http_path, access_token=token
        )
        self._cursor = self._connection.cursor()

    # -- naming ------------------------------------------------------------

    @property
    def schema(self) -> str:
        return f"{self.catalog}.{BRONZE_SCHEMA}"

    def table_name(self, table: str) -> str:
        return f"{self.schema}.{table}"

    def landing_dir(self, table: str) -> str:
        """Folder in the volume that holds one table's files.

        Volume paths always have the form /Volumes/<catalog>/<schema>/<volume>/...
        """
        return f"/Volumes/{self.catalog}/{BRONZE_SCHEMA}/{LANDING_VOLUME}/{table}"

    # -- SQL ---------------------------------------------------------------

    def run(self, statement: str) -> list:
        """Run one statement and return its rows.

        Statements with nothing to return (CREATE, DROP) give an empty list on
        a SQL warehouse, so no error is swallowed here: if fetching fails, the
        caller sees it.
        """
        self._cursor.execute(statement)
        return self._cursor.fetchall()

    def table_exists(self, table: str) -> bool:
        return bool(self.run(f"show tables in {self.schema} like '{table}'"))

    def ensure_schema_and_volume(self) -> None:
        self.run(
            f"create schema if not exists {self.schema} "
            "comment 'Raw Olist data exactly as it arrived, plus ingestion metadata.'"
        )
        # A managed volume: Databricks picks the storage location, as it does
        # for managed tables. Dropping the volume deletes the files.
        self.run(
            f"create volume if not exists {self.schema}.{LANDING_VOLUME} "
            "comment 'Landing zone: CSV files uploaded by ingestion/load_bronze.py.'"
        )

    def ensure_table(self, source: SourceTable, columns: list[str]) -> None:
        """Create the bronze table if it does not exist yet.

        Every source column is a STRING. Bronze is meant to be a faithful copy
        of what arrived: nothing is rejected and nothing is reinterpreted.
        Letting the warehouse guess types would silently damage data (the zip
        prefix "01037" would become the number 1037) and a single bad value
        could fail the whole load. Casting happens in the dbt staging models,
        where it is visible in SQL and covered by tests.
        """
        for column in columns:
            if not IDENTIFIER_RE.match(column):
                raise ValueError(f"Unexpected column name in {source.csv_name}: {column!r}")
        column_sql = ",\n    ".join(f"{c} string" for c in columns)
        self.run(
            f"""create table if not exists {self.table_name(source.table)} (
    {column_sql},
    _ingested_at timestamp comment 'When the loader wrote this row (UTC).',
    _source_file string comment 'Volume path of the CSV file this row came from.'
)
comment '{sql_text(source.comment)}'"""
        )

    def copy_into(self, source: SourceTable, columns: list[str], file_names: list[str]) -> int:
        """Load the named files from the table's landing folder. Returns rows inserted.

        COPY INTO remembers, per target table, which files it has already
        loaded, and skips them. That is what makes a re-run safe: asking for a
        month that is already in the table inserts nothing. Observed on this
        workspace: a file is recognised by its path, so new content uploaded
        under an old name is skipped too (upload() below refuses to do that).

        The file list is explicit (FILES = ...) so a run loads exactly the
        months it was asked for, not whatever happens to be in the folder.

        `_metadata` is a hidden column every file read exposes; file_path is
        the full path of the file the row came from.
        """
        inserted = 0
        # FILES accepts at most 1000 names per statement.
        for start in range(0, len(file_names), 500):
            chunk = file_names[start:start + 500]
            files_sql = ", ".join(f"'{name}'" for name in chunk)
            result = self.run(
                f"""copy into {self.table_name(source.table)}
from (
    select
        {", ".join(columns)},
        current_timestamp() as _ingested_at,
        _metadata.file_path as _source_file
    from '{self.landing_dir(source.table)}/'
)
fileformat = csv
files = ({files_sql})
format_options (
    'header' = 'true',
    'multiLine' = 'true',
    'quote' = '"',
    'escape' = '"',
    'encoding' = 'UTF-8'
)"""
            )
            if not result:
                # COPY INTO always reports one row of counts. Nothing back means
                # something is wrong; do not report it as "0 rows inserted".
                raise RuntimeError(f"COPY INTO {source.table} returned no result row.")
            inserted += int(result[0]["num_inserted_rows"])
        return inserted

    def rows_per_file(self, table: str) -> dict[str, int]:
        """Row count per source file name currently in a bronze table."""
        result = self.run(
            f"select regexp_extract(_source_file, '[^/]+$', 0) as file_name, count(*) as n "
            f"from {self.table_name(table)} group by 1"
        )
        return {row["file_name"]: int(row["n"]) for row in result}

    # -- files -------------------------------------------------------------

    def upload(self, table: str, file_name: str, content: bytes) -> bool:
        """Upload one file. Returns True if bytes were sent.

        Three cases:

        * not in the volume yet: upload it;
        * already there with the same size: skip (a time saver only; the
          guarantee against duplicate rows comes from COPY INTO);
        * already there with a DIFFERENT size: stop. Overwriting would leave
          the volume and the table disagreeing, because COPY INTO has already
          marked that path as loaded and would not read the new content.

        Files in the landing zone are therefore write-once. Changed data must
        arrive under a new name.
        """
        from databricks.sdk.errors import NotFound

        path = f"{self.landing_dir(table)}/{file_name}"
        try:
            existing = self._files.get_metadata(path).content_length
        except NotFound:
            existing = None
        if existing == len(content):
            return False
        if existing is not None:
            raise LandingFileConflict(
                f"{table}/{file_name} is already in the landing volume with a different "
                f"size ({existing} bytes there, {len(content)} bytes here). Landing files "
                "are write-once: COPY INTO would not reload a replaced file. If the "
                "source data really changed, see 'Redoing a table' in docs/BRONZE.md."
            )
        # overwrite=False: if another run created the file in the meantime,
        # fail instead of replacing it.
        self._files.upload(path, io.BytesIO(content), overwrite=False)
        return True

    def close(self) -> None:
        self._cursor.close()
        self._connection.close()
