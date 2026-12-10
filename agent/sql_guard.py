"""The check every statement passes before `run_sql` sends it to the warehouse.

What it enforces, on the parsed statement (sqlglot, Databricks dialect), not
on its text:

* exactly one statement;
* a query: SELECT, or a set operation of SELECTs (UNION ...), optionally
  starting with WITH. Nothing else, anywhere in the tree;
* every table is `gold.<name>` (or `<catalog>.gold.<name>` with the
  configured catalog), or the name of a CTE defined in the statement, read
  as it is now (no time travel, no stream);
* no table-valued function and no function that turns a string into a table,
  reads files, reaches the network, reads secrets, or names the user or the
  workspace;
* a function sqlglot does not know by name must be on a short allow-list,
  so a user-defined function, or a built-in added next year, is refused.

The statement that runs is NOT the text that was submitted: it is the SQL
regenerated from the parsed tree, without comments and without hints. What
was checked is what runs, so a comment or an odd token that this parser and
the warehouse's parser would read differently cannot smuggle anything
through. The regenerated text is parsed and checked once more before it is
returned. That second pass checks the same RULES and that the same tables
are read; it cannot check that the two texts MEAN the same. One case where
regenerating is known to change the meaning is refused outright (the
two-argument datediff, see _check_tokens), and others may exist.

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


# The root of the statement must be one of these (or one of these in
# parentheses, which sqlglot calls a Subquery).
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
    # TRANSFORM(...) USING 'command' pipes rows through a program.
    "QueryTransform",
    # Time travel (VERSION AS OF, TIMESTAMP AS OF, FOR SYSTEM_TIME AS OF):
    # the metrics are defined on gold as it is now, and an old version of a
    # table is not what the tests and the dashboard describe.
    "Version",
    # STREAM(table) / STREAM table.
    "Stream",
    # `gold.t@v1` parses as a parameter and would be regenerated as broken
    # SQL; no query here has a use for parameters or placeholders.
    "Parameter", "Placeholder", "SessionParameter",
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
    # name the person who owns the token, or the workspace; result rows are
    # not masked, so the value would be sent to the model provider
    "current_user", "session_user", "user", "current_recipient",
    "is_member", "is_account_group_member", "version",
    "input_file_name", "input_file_block_start", "input_file_block_length",
})
# Every ai_* function calls a model endpoint from inside the warehouse.
# current_*: the catalog, schema, metastore, engine version, identity claims.
# Only the clock is let through.
_FORBIDDEN_FUNCTION_PREFIXES = ("ai_", "current_", "input_file_")
_ALLOWED_DESPITE_PREFIX = frozenset({"current_date", "current_timestamp", "current_timezone"})

# Names that Databricks runs as a function even without parentheses. Written
# bare, sqlglot reads them as a column, so the function check never sees
# them: `select user from gold.obt_orders` returns the token owner's name.
_FORBIDDEN_BARE_NAMES = frozenset({
    "user", "current_user", "session_user", "current_catalog", "current_schema",
    "current_database", "current_metastore", "current_version", "current_recipient",
})

# The hidden column every table read exposes; it holds storage paths.
_FORBIDDEN_IDENTIFIERS = frozenset({"_metadata"})

# sqlglot gives a class of its own to the functions it knows (SUM, DATE_TRUNC,
# several hundred). Anything else arrives as "Anonymous": a built-in it has
# not modelled, a built-in that does not exist yet, or a user-defined
# function, and from here they cannot be told apart. So an anonymous function
# passes only if it is on this list of harmless built-ins. A refusal costs
# the model one retry; an unknown function that runs could cost more.
_ALLOWED_ANONYMOUS_FUNCTIONS = frozenset({
    # casts written as functions
    "bigint", "int", "smallint", "tinyint", "double", "float", "decimal", "string",
    "date", "timestamp", "boolean",
    # numbers
    "bround", "e", "expm1", "log1p", "pmod", "positive", "negative", "nullifzero",
    "zeroifnull", "try_to_number", "format_number",
    # aggregates
    "mean", "std", "every", "try_avg", "try_sum",
    # dates
    "date_part", "make_date", "make_timestamp", "weekday", "try_to_timestamp",
    # text and the rest
    "btrim", "octet_length", "to_varchar", "isnull", "isnotnull", "hash", "xxhash64",
    "cardinality", "typeof",
})

# What may follow LATERAL / LATERAL VIEW: the generators that unpack an
# array or a map of the row itself, or a correlated subquery (whose tables
# are checked like any other).
_ALLOWED_LATERAL_FUNCTIONS = frozenset({
    "explode", "explode_outer", "posexplode", "posexplode_outer", "inline", "inline_outer",
})


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


_NODE_MESSAGES = {
    "Version": "Time travel (VERSION AS OF, TIMESTAMP AS OF) is not allowed; read the table as it is now.",
    "Stream": "STREAM is not allowed; read the table by name.",
    "QueryTransform": "TRANSFORM ... USING is not allowed.",
    "Parameter": "Parameters and the table@version syntax are not allowed.",
    "Placeholder": "Parameters and placeholders are not allowed; write the values in the SQL.",
    "SessionParameter": "Session parameters are not allowed.",
}


def _check_tree(tree: exp.Expression, catalog: str | None) -> tuple[str, ...]:
    """Raise SqlRejected unless `tree` is a read-only query on gold."""
    root = tree
    while isinstance(root, exp.Subquery):       # (select ...) order by 1
        root = root.this
    if not isinstance(root, _QUERY_ROOTS):
        raise SqlRejected(
            f"Only SELECT queries are allowed; this is a {type(root).__name__.upper()} statement."
        )

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            kind = type(node).__name__
            raise SqlRejected(
                _NODE_MESSAGES.get(kind) or f"Only SELECT queries are allowed; found {kind.upper()}."
            )
        if isinstance(node, exp.Func):
            name = _function_name(node)
            if name in _FORBIDDEN_FUNCTIONS or (
                name.startswith(_FORBIDDEN_FUNCTION_PREFIXES) and name not in _ALLOWED_DESPITE_PREFIX
            ):
                raise SqlRejected(f"The function {name}() is not allowed.")
            if isinstance(node, exp.Anonymous) and name not in _ALLOWED_ANONYMOUS_FUNCTIONS:
                raise SqlRejected(
                    f"The function {name}() is not on the list of functions this tool accepts "
                    "(user-defined and uncommon functions are refused). Rewrite the query "
                    "with standard SQL functions."
                )
        if isinstance(node, exp.Identifier) and str(node.this).lower() in _FORBIDDEN_IDENTIFIERS:
            raise SqlRejected(f"The column {node.this} is not allowed.")
        if (isinstance(node, exp.Column) and not node.table
                and node.name.lower() in _FORBIDDEN_BARE_NAMES):
            raise SqlRejected(f"{node.name} is not allowed: it names the user or the workspace.")
        if isinstance(node, exp.Lateral):
            body = node.this
            if not isinstance(body, exp.Subquery) and not (
                isinstance(body, exp.Func) and _function_name(body) in _ALLOWED_LATERAL_FUNCTIONS
            ):
                raise SqlRejected(
                    "After LATERAL only explode, posexplode, inline or a subquery is allowed."
                )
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


def _check_tokens(sql: str) -> None:
    """Refuse two forms that would give a wrong answer without an error.

    Both are invisible in the parsed tree, so they are looked for in the
    tokens of the submitted text.

    * datediff(end, start) with two arguments counts calendar days: bought
      at 23:00 and delivered at 01:00 the next day is 1. sqlglot stores it
      like the three-argument form and writes it back as
      DATEDIFF(DAY, start, end), which on Databricks counts whole 24-hour
      periods between timestamps: 0. The same question, a different number.
    * 'sant''ana': a doubled apostrophe inside a string. Here regenerating
      changes nothing: sqlglot writes CONCAT('sant', 'ana'), and this
      warehouse reads the doubled form the same way (it returned `santana`
      for it). But whoever writes it means an apostrophe, and would get a
      filter that silently matches no city. (Two adjacent strings are
      refused whatever was meant.)
    """
    tokens = list(sqlglot.tokenize(sql, read=DIALECT))
    for position, token in enumerate(tokens):
        kind = token.token_type.name
        following = tokens[position + 1] if position + 1 < len(tokens) else None
        if kind == "STRING" and following is not None and following.token_type.name == "STRING":
            raise SqlRejected(
                "Two string literals side by side, or a doubled apostrophe inside a string, "
                "are not accepted. Write an apostrophe inside a string with a backslash: "
                "'sant\\'ana'."
            )
        if (str(token.text).lower() in ("datediff", "date_diff") and following is not None
                and following.token_type.name == "L_PAREN"):
            depth, commas = 0, 0
            for inner in tokens[position + 1:]:
                inner_kind = inner.token_type.name
                if inner_kind == "L_PAREN":
                    depth += 1
                elif inner_kind == "R_PAREN":
                    depth -= 1
                    if depth == 0:
                        break
                elif inner_kind == "COMMA" and depth == 1:
                    commas += 1
            if commas == 1:
                raise SqlRejected(
                    "datediff with two arguments is not accepted here. For days between two "
                    "dates write datediff(DAY, start, end) on DATE values (cast timestamps "
                    "with cast(x as date) to count calendar days), or use the precomputed "
                    "columns days_to_deliver, estimated_days_to_deliver and delivery_delay_days."
                )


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
        _check_tokens(sql)
        tree = _parse_one(sql)
        # Optimizer hints (/*+ BROADCAST(t) */) are dropped: they name table
        # aliases in a way the table check would misread, and no query on
        # 100,000 orders needs one.
        for hint in list(tree.find_all(exp.Hint)):
            hint.pop()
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
