"""The check every statement passes before `run_sql` sends it to the warehouse.

What it enforces, on the parsed statement (sqlglot, Databricks dialect), not
on its text:

* exactly one statement;
* a query: SELECT, or a set operation of SELECTs (UNION ...), optionally
  starting with WITH. Nothing else, anywhere in the tree;
* every table is `gold.<name>` (or `<catalog>.gold.<name>` with the
  configured catalog), or the name of a CTE defined in the statement;
* no table-valued function and no function that turns a string into a table,
  reads files, reaches the network, reads secrets or names the user.

The statement that runs is NOT the text that was submitted: it is the SQL
regenerated from the parsed tree, without comments. What was checked is what
runs, so a comment or an odd token that this parser and the warehouse's
parser would read differently cannot smuggle anything through. The
regenerated text is parsed and checked once more before it is returned.

THIS IS NOT A SECURITY BOUNDARY. It is a seat belt for a model that makes
mistakes, written with a deny-list that cannot be complete (a new built-in
function, a user-defined function, a parser bug). The boundary is the
warehouse's own permissions: see docs/AGENT.md, "Read-only: what is enforced
and what is not".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

# sqlglot logs a warning for syntax it does not model before returning a
# Command node. The guard refuses those nodes; the log line adds nothing.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

DIALECT = "databricks"
ALLOWED_SCHEMA = "gold"
MAX_SQL_CHARS = 8000


class SqlRejected(ValueError):
    """The statement is not a single read-only query on gold."""


@dataclass(frozen=True)
class CheckedSql:
    submitted: str          # the text as the model wrote it
    executed: str           # regenerated from the parsed tree; this is what runs
    tables: tuple[str, ...]  # gold tables read, as "gold.<name>", sorted


def _types(*names: str) -> tuple[type, ...]:
    """Expression classes by name, skipping any this sqlglot version lacks."""
    return tuple(getattr(exp, name) for name in names if hasattr(exp, name))


# The root of the statement must be one of these.
_QUERY_ROOTS = _types("Select", "Union", "Intersect", "Except")

# None of these may appear anywhere, at the root or nested. Command is what
# sqlglot returns for syntax it does not model (EXECUTE IMMEDIATE, EXPLAIN,
# CALL ...): unknown means refused. Into is `SELECT ... INTO t`, which this
# dialect would regenerate as CREATE TABLE.
_FORBIDDEN_NODES = _types(
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterColumn",
    "TruncateTable", "Command", "Set", "Use", "Into", "Copy", "Grant", "Revoke",
    "Describe", "Show", "Pragma", "Transaction", "Commit", "Rollback", "Cache",
    "Uncache", "Refresh", "Analyze", "Comment", "Kill", "LoadData", "Export",
    "Attach", "Detach", "Lock", "Declare", "Execute",
)

# Functions refused by name. Why each group is here:
_FORBIDDEN_FUNCTIONS = frozenset({
    # a string becomes a table or column name, so the table check is blind
    "identifier", "table_changes", "stream", "table",
    # read files or streams from outside the schema
    "read_files", "read_kafka", "read_kinesis", "read_pubsub", "read_pulsar",
    "read_state_metadata", "read_statestore", "cloud_files_state", "event_log",
    "list_secrets",
    # secrets and the network
    "secret", "try_secret", "http_request", "remote_query", "vector_search",
    # run arbitrary JVM code
    "java_method", "reflect", "try_reflect",
    # name the person who owns the token; the result would be sent to the
    # model provider
    "current_user", "session_user", "user", "current_recipient",
    "is_member", "is_account_group_member",
})
# Every ai_* function calls a model endpoint from inside the warehouse.
_FORBIDDEN_FUNCTION_PREFIXES = ("ai_",)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _check_tree(tree: exp.Expression, catalog: str | None) -> tuple[str, ...]:
    """Raise SqlRejected unless `tree` is a read-only query on gold."""
    if not isinstance(tree, _QUERY_ROOTS):
        raise SqlRejected(
            f"Only SELECT queries are allowed; this is a {type(tree).__name__.upper()} statement."
        )

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise SqlRejected(
                f"Only SELECT queries are allowed; found {type(node).__name__.upper()}."
            )
        if isinstance(node, exp.Func):
            name = _function_name(node)
            if name in _FORBIDDEN_FUNCTIONS or name.startswith(_FORBIDDEN_FUNCTION_PREFIXES):
                raise SqlRejected(f"The function {name}() is not allowed.")
        # schema.function(...): a user-defined function. Built-ins are never
        # qualified, and what a UDF does cannot be known from here.
        if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
            raise SqlRejected("Calls to user-defined (schema-qualified) functions are not allowed.")

    cte_names = {str(cte.alias).lower() for cte in tree.find_all(exp.CTE)}
    tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SqlRejected(
                "Table-valued functions are not allowed; read gold tables by name."
            )
        name, schema, table_catalog = table.name, table.db, table.catalog
        if not schema:
            if name.lower() in cte_names:
                continue
            raise SqlRejected(
                f"Table {name!r} has no schema. Write it as {ALLOWED_SCHEMA}.{name}."
            )
        if schema.lower() != ALLOWED_SCHEMA:
            raise SqlRejected(
                f"Table {schema}.{name} is outside the {ALLOWED_SCHEMA} schema; "
                f"only {ALLOWED_SCHEMA} can be read."
            )
        if table_catalog and (catalog is None or table_catalog.lower() != catalog.lower()):
            raise SqlRejected(
                f"Do not name a catalog; write the table as {ALLOWED_SCHEMA}.{name}."
            )
        tables.add(f"{ALLOWED_SCHEMA}.{name.lower()}")
    return tuple(sorted(tables))


def _parse_one(sql: str) -> exp.Expression:
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as error:
        # First line only: the rest is a rendering of the SQL itself.
        reason = str(error).splitlines()[0][:200] if str(error) else "syntax error"
        raise SqlRejected(f"The SQL could not be parsed: {reason}") from None
    if not statements:
        raise SqlRejected("The SQL is empty.")
    if len(statements) > 1:
        raise SqlRejected(
            f"Exactly one statement is allowed; found {len(statements)}."
        )
    return statements[0]


def check_sql(sql: str, catalog: str | None = None) -> CheckedSql:
    """Return the statement to execute, or raise SqlRejected with the reason.

    `catalog` is the catalog the connection uses. A three-part table name is
    accepted only when its catalog is this one.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SqlRejected("The SQL is empty.")
    if len(sql) > MAX_SQL_CHARS:
        raise SqlRejected(f"The SQL is longer than {MAX_SQL_CHARS} characters.")

    try:
        tree = _parse_one(sql)
        tables = _check_tree(tree, catalog)

        executed = tree.sql(dialect=DIALECT, comments=False)
        # The text that will run, read back and checked as strictly as the
        # original. If generating changed what the statement is, stop here.
        regenerated_tables = _check_tree(_parse_one(executed), catalog)
    except SqlRejected:
        raise
    except Exception as error:
        # Fail closed. A statement the parser or the generator chokes on in
        # some way nobody foresaw is refused, not run and not a crash.
        raise SqlRejected(
            f"The SQL could not be checked ({type(error).__name__}); rewrite it more simply."
        ) from None
    if regenerated_tables != tables:
        raise SqlRejected("The SQL changed meaning when it was normalised; rewrite it more simply.")

    return CheckedSql(submitted=sql, executed=executed, tables=tables)
