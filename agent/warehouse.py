"""`run_sql`: one checked query on the prod gold schema, through the SQL
warehouse.

The order of events for every statement:

1. agent/sql_guard.py parses it and refuses anything but a single SELECT on
   gold. Nothing reaches the warehouse before that.
2. The regenerated statement runs on a connection whose default catalog and
   schema are the project's catalog and `gold`, with a server-side statement
   timeout.
3. At most `max_rows` rows are fetched; one more is asked for only to know
   whether the result was cut. A single value longer than MAX_CELL_CHARS is
   cut too, so one cell cannot carry a whole table out.

Connection settings come from the same environment variables dbt uses. If
DATABRICKS_AGENT_TOKEN is set it is used in place of DATABRICKS_TOKEN: that
is the hook for giving the agent a token that can only read (docs/AGENT.md).
No value is ever printed, and ERROR TEXT is masked before it is returned,
because whatever this module returns is sent to the model provider. RESULT
ROWS ARE NOT MASKED: they are the data the question asked for. Keeping
workspace details out of them is the guard's job (it refuses the functions
and columns that return them), not this module's.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from agent.sql_guard import ALLOWED_SCHEMA, CheckedSql, check_sql

DEFAULT_MAX_ROWS = 200
DEFAULT_TIMEOUT_SECONDS = 60
MAX_CELL_CHARS = 500
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class WarehouseError(Exception):
    """The warehouse refused or failed the statement. The text is masked."""

    def __init__(self, message: str, sql_executed: str | None = None) -> None:
        super().__init__(message)
        self.sql_executed = sql_executed   # the statement that was sent


class ConfigurationError(Exception):
    """An environment variable the agent needs is missing or malformed."""


@dataclass
class QueryResult:
    sql_submitted: str
    sql_executed: str
    tables: tuple[str, ...]
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)   # JSON-safe values
    row_count: int = 0          # rows returned here (at most max_rows)
    truncated: bool = False     # True: the query had more rows than max_rows
    cells_cut: bool = False     # True: at least one value was longer than MAX_CELL_CHARS
    seconds: float = 0.0


def json_safe(value: Any) -> Any:
    """A value as it can be written to JSON without losing what it says.

    Decimals become strings ("14738387.06"), never floats: a float would
    turn an exact amount into an approximation before the model reads it.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    return str(value)


def cap_cell(value: Any) -> tuple[Any, bool]:
    """A JSON-safe value, cut if it is longer than MAX_CELL_CHARS. -> (value, was_cut)

    The row limit counts rows, not size: `to_json(collect_list(struct(*)))`
    returns a whole table in one cell of one row.
    """
    if isinstance(value, str):
        text = value
    elif isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False)
        if len(text) <= MAX_CELL_CHARS:
            return value, False
    else:
        return value, False
    if len(text) <= MAX_CELL_CHARS:
        return value, False
    return f"{text[:MAX_CELL_CHARS]}... [cut: the value has {len(text)} characters]", True


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigurationError(
            f"Environment variable {name} is not set. "
            "Load them first with:  . .\\scripts\\load-env.ps1"
        )
    return value


class GoldWarehouse:
    """Runs checked, read-only queries on gold. Connects on first use."""

    def __init__(self, max_rows: int = DEFAULT_MAX_ROWS,
                 timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> None:
        self.max_rows = int(max_rows)
        self.timeout_seconds = int(timeout_seconds)
        self._host_as_given = _require_env("DATABRICKS_HOST")
        # The variable is documented as a bare hostname. If it was pasted
        # with https:// or a trailing slash, connect to, and mask, the name.
        self._host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", self._host_as_given,
                            flags=re.IGNORECASE).strip("/").split("/")[0]
        self._http_path = _require_env("DATABRICKS_HTTP_PATH")
        self._token = os.environ.get("DATABRICKS_AGENT_TOKEN", "").strip() or _require_env(
            "DATABRICKS_TOKEN"
        )
        self.catalog = _require_env("DATABRICKS_CATALOG")
        if not IDENTIFIER_RE.match(self.catalog):
            raise ConfigurationError(
                "DATABRICKS_CATALOG must be a plain identifier (letters, digits, _)."
            )
        self._connection = None

    # -- what may be shown ---------------------------------------------------

    def mask(self, text: str) -> str:
        """Remove what identifies the workspace or a person from error text."""
        for secret in (self._token, self._host_as_given, self._host, self._http_path,
                       self._http_path.rstrip("/").rsplit("/", 1)[-1], self._host.split(".")[0]):
            if secret:
                text = text.replace(secret, "<hidden>")
        text = re.sub(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", "<e-mail>", text)
        return re.sub(r"[0-9a-f]{16,}|[0-9]{9,}", "<id>", text)

    def safe_error(self, error: Exception) -> str:
        text = re.split(r"\.?\s*Config:", str(error), maxsplit=1)[0]
        # The first lines hold the error class and message; the rest is a
        # stack of the SQL engine that helps nobody.
        text = " ".join(text.split())
        return f"{type(error).__name__}: {self.mask(text)[:500]}"

    # -- running -------------------------------------------------------------

    def _connect(self):
        from databricks import sql  # imported late: tests need no driver

        return sql.connect(
            server_hostname=self._host,
            http_path=self._http_path,
            access_token=self._token,
            # An unqualified name could only ever resolve inside gold.
            catalog=self.catalog,
            schema=ALLOWED_SCHEMA,
            # Enforced by the warehouse: a statement still running after this
            # many seconds is cancelled there, whatever this process does.
            session_configuration={"STATEMENT_TIMEOUT": str(self.timeout_seconds)},
        )

    def _execute(self, statement: str) -> tuple[list[str], list[list[Any]], bool]:
        if self._connection is None:
            self._connection = self._connect()
        with self._connection.cursor() as cursor:
            cursor.execute(statement)
            fetched = cursor.fetchmany(self.max_rows + 1)
            columns = [column[0] for column in cursor.description or []]
        truncated = len(fetched) > self.max_rows
        rows = [[json_safe(value) for value in row] for row in fetched[: self.max_rows]]
        return columns, rows, truncated

    def _reset_connection(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:   # it is being thrown away because it is broken
                pass

    def run(self, sql: str) -> QueryResult:
        """Check and run one query. Raises SqlRejected or WarehouseError."""
        checked: CheckedSql = check_sql(sql, catalog=self.catalog)
        started = time.perf_counter()
        try:
            columns, rows, truncated = self._execute(checked.executed)
        except Exception as error:  # the driver raises many types
            # ServerOperationError is the warehouse saying no to this
            # statement (a bad column, a timeout): the session is fine.
            # Anything else may be a dropped session or a network failure,
            # so the connection is discarded and the next call opens a new
            # one. The statement is not retried here; the caller decides.
            if type(error).__name__ != "ServerOperationError":
                self._reset_connection()
            raise WarehouseError(self.safe_error(error), sql_executed=checked.executed) from None
        cells_cut = False
        for row in rows:
            for position, value in enumerate(row):
                row[position], was_cut = cap_cell(value)
                cells_cut = cells_cut or was_cut
        return QueryResult(
            sql_submitted=checked.submitted,
            sql_executed=checked.executed,
            tables=checked.tables,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            cells_cut=cells_cut,
            seconds=round(time.perf_counter() - started, 3),
        )

    def close(self) -> None:
        self._reset_connection()
