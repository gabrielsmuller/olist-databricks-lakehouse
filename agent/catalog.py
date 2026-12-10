"""Loads the two sources of documentation the agent works from, and checks
that they agree.

* metrics/catalog.yml: what each business metric means (written by hand).
* target/manifest.json: what dbt knows about the gold models, their columns
  and the descriptions in models/marts/_marts__models.yml. `dbt parse` writes
  it; nothing here connects to the warehouse.

`validate()` is the check CI runs: every table and column the catalog names
must exist in the manifest, every formula must parse, and the columns a
formula mentions must be the ones the metric declares.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

from agent.sql_guard import ALLOWED_SCHEMA, DIALECT, SqlRejected, check_sql

REPO = Path(__file__).resolve().parent.parent
CATALOG_FILE = REPO / "metrics" / "catalog.yml"
MANIFEST_FILE = REPO / "target" / "manifest.json"

GRAINS = ("order", "item")
GRAIN_TABLES = {"order": ("gold.obt_orders", "o"), "item": ("gold.fct_order_items", "f")}


class CatalogError(Exception):
    """The catalog or the manifest is missing or cannot be used."""


@dataclass(frozen=True)
class GoldColumn:
    name: str
    data_type: str
    description: str


@dataclass(frozen=True)
class GoldModel:
    name: str                       # e.g. "obt_orders"
    description: str
    columns: dict[str, GoldColumn] = field(default_factory=dict)

    @property
    def table(self) -> str:
        return f"{ALLOWED_SCHEMA}.{self.name}"


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def load_catalog(path: Path | None = None) -> dict:
    path = Path(path or CATALOG_FILE)
    if not path.exists():
        raise CatalogError(f"Metrics catalog not found: {path.name}")
    with path.open(encoding="utf-8") as handle:
        catalog = yaml.safe_load(handle)
    if not isinstance(catalog, dict) or "metrics" not in catalog:
        raise CatalogError("The metrics catalog must be a mapping with a 'metrics' list.")
    return catalog


def manifest_path() -> Path:
    """AGENT_MANIFEST overrides the default target/manifest.json."""
    return Path(os.environ.get("AGENT_MANIFEST") or MANIFEST_FILE)


def load_gold_models(path: Path | None = None) -> dict[str, GoldModel]:
    """The gold models in the manifest, by table name ("gold.obt_orders").

    A model is gold when its configured schema is `gold`. The manifest's own
    `schema` and `relation_name` are NOT used: they depend on the target dbt
    parsed with (dev_gold locally, ci_pr7_gold in CI) and the relation name
    carries the catalog. The agent always reads prod, whose schema is the
    bare `gold`.
    """
    path = Path(path or manifest_path())
    if not path.exists():
        raise CatalogError(
            "dbt manifest not found. Run `dbt parse` once to write target/manifest.json "
            "(it needs no warehouse), or point AGENT_MANIFEST at one."
        )
    with path.open(encoding="utf-8") as handle:
        manifest = json.load(handle)

    models: dict[str, GoldModel] = {}
    for node in manifest.get("nodes", {}).values():
        if node.get("resource_type") != "model":
            continue
        if (node.get("config") or {}).get("schema") != ALLOWED_SCHEMA:
            continue
        columns = {
            name.lower(): GoldColumn(
                name=name.lower(),
                data_type=str(column.get("data_type") or ""),
                description=_one_line(column.get("description")),
            )
            for name, column in (node.get("columns") or {}).items()
        }
        model = GoldModel(
            name=node["name"], description=_one_line(node.get("description")), columns=columns
        )
        models[model.table] = model
    if not models:
        raise CatalogError("The dbt manifest holds no model configured for the gold schema.")
    return dict(sorted(models.items()))


# --------------------------------------------------------------------------
# Building SQL from catalog entries
# --------------------------------------------------------------------------

def metric_sql(metric: dict, dimension: dict | None = None) -> str:
    """The query for a metric, alone or grouped by one of its dimensions."""
    if dimension is None:
        return (
            f"select {metric['expression']} as {metric['id']} "
            f"from {metric['from']} where {metric['filter']}"
        )
    part = dimension[metric["grain"]]
    join = f" {part['join']}" if part.get("join") else ""
    return (
        f"select {part['expression']} as {dimension['id']}, "
        f"{metric['expression']} as {metric['id']} "
        f"from {metric['from']}{join} where {metric['filter']} group by 1"
    )


def referenced_columns(sql: str) -> dict[str, set[str]]:
    """Columns a query mentions, per gold table, resolved through aliases.

    Every column in a catalog formula carries its table alias (o., f., p.,
    s., b.), which is what makes this exact without a schema. A column on an
    alias that names a subquery (the `b` bridge) is skipped: the subquery's
    own columns are found where they are selected.
    """
    tree = sqlglot.parse_one(sql, read=DIALECT)
    alias_to_table: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        full = f"{table.db.lower()}.{table.name.lower()}"
        alias_to_table[(table.alias or table.name).lower()] = full
    subquery_aliases = {
        str(sub.alias).lower() for sub in tree.find_all(exp.Subquery) if sub.alias
    }

    found: dict[str, set[str]] = {}
    for column in tree.find_all(exp.Column):
        alias = column.table.lower()
        if not alias:
            raise CatalogError(f"Column {column.name!r} has no table alias in: {sql}")
        if alias in subquery_aliases:
            continue
        if alias not in alias_to_table:
            raise CatalogError(f"Unknown table alias {alias!r} in: {sql}")
        found.setdefault(alias_to_table[alias], set()).add(column.name.lower())
    return found


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _declared(columns: Any) -> dict[str, set[str]]:
    if not isinstance(columns, dict):
        return {}
    return {str(table): {str(c).lower() for c in names or []} for table, names in columns.items()}


def _check_columns_exist(where: str, declared: dict[str, set[str]],
                         models: dict[str, GoldModel], problems: list[str]) -> None:
    for table, names in declared.items():
        if table not in models:
            problems.append(f"{where}: table {table} is not a gold model in the dbt manifest")
            continue
        for name in sorted(names - set(models[table].columns)):
            problems.append(f"{where}: column {table}.{name} is not in the dbt manifest")


def _check_sql(where: str, sql: str, declared: dict[str, set[str]],
               problems: list[str]) -> None:
    """The SQL passes the agent's own guard and uses exactly `declared`."""
    try:
        check_sql(sql)
        used = referenced_columns(sql)
    except (SqlRejected, CatalogError, SqlglotError) as error:
        problems.append(f"{where}: {error}")
        return
    if used != declared:
        missing = {t: sorted(c - declared.get(t, set())) for t, c in used.items()}
        extra = {t: sorted(c - used.get(t, set())) for t, c in declared.items()}
        missing = {t: c for t, c in missing.items() if c}
        extra = {t: c for t, c in extra.items() if c}
        problems.append(
            f"{where}: 'columns' does not match the SQL "
            f"(used but not declared: {missing or 'none'}; declared but not used: {extra or 'none'})"
        )


def validate(catalog: dict, models: dict[str, GoldModel]) -> list[str]:
    """Every problem found, as text. An empty list means the catalog is sound."""
    problems: list[str] = []
    order_sets = catalog.get("order_sets") or {}
    dimensions = {d.get("id"): d for d in catalog.get("dimensions") or []}
    metrics = catalog.get("metrics") or []

    if len(dimensions) != len(catalog.get("dimensions") or []):
        problems.append("dimensions: ids are missing or repeated")
    ids = [m.get("id") for m in metrics]
    if len(set(ids)) != len(ids) or None in ids:
        problems.append("metrics: ids are missing or repeated")

    for name, order_set in order_sets.items():
        if order_set.get("table") not in models:
            problems.append(f"order_sets.{name}: table {order_set.get('table')} is not a gold model")

    for dimension in dimensions.values():
        where = f"dimension {dimension.get('id')}"
        if not any(grain in dimension for grain in GRAINS):
            problems.append(f"{where}: needs an 'order' or an 'item' block")
        for required in ("name", "definition"):
            if not dimension.get(required):
                problems.append(f"{where}: '{required}' is missing")
        for grain in GRAINS:
            if grain in dimension:
                _check_columns_exist(
                    f"{where} ({grain})", _declared(dimension[grain].get("columns")),
                    models, problems,
                )

    for metric in metrics:
        where = f"metric {metric.get('id')}"
        missing = [
            key for key in ("id", "name", "definition", "unit", "grain", "order_set", "from",
                            "expression", "filter", "columns", "breakdowns")
            if not metric.get(key)
        ]
        if missing:
            problems.append(f"{where}: missing {', '.join(missing)}")
            continue
        if metric["grain"] not in GRAINS:
            problems.append(f"{where}: grain must be one of {GRAINS}")
            continue
        table, alias = GRAIN_TABLES[metric["grain"]]
        if metric["from"] != f"{table} as {alias}":
            problems.append(f"{where}: an {metric['grain']}-grain metric reads '{table} as {alias}'")
            continue
        order_set = order_sets.get(metric["order_set"])
        if order_set is None:
            problems.append(f"{where}: unknown order_set {metric['order_set']!r}")
        elif _one_line(order_set.get("filter")) != _one_line(metric["filter"]):
            problems.append(f"{where}: filter differs from order_sets.{metric['order_set']}")

        declared = _declared(metric["columns"])
        _check_columns_exist(where, declared, models, problems)
        _check_sql(where, metric_sql(metric), declared, problems)

        for dimension_id in metric["breakdowns"]:
            dimension = dimensions.get(dimension_id)
            if dimension is None:
                problems.append(f"{where}: unknown breakdown {dimension_id!r}")
                continue
            if metric["grain"] not in dimension:
                problems.append(
                    f"{where}: breakdown {dimension_id} has no {metric['grain']}-grain form"
                )
                continue
            both = {t: set(c) for t, c in declared.items()}
            for t, c in _declared(dimension[metric["grain"]].get("columns")).items():
                both.setdefault(t, set()).update(c)
            _check_sql(f"{where} by {dimension_id}", metric_sql(metric, dimension), both, problems)

    return problems
