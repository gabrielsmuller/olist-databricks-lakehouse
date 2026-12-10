"""`search_docs`: keyword search over the metrics catalog and the dbt
descriptions of the gold models, and the same material as one text for the
"whole catalog in the instructions" mode.

The search is BM25, the ranking classic search engines use, written out here
in forty lines so the project gains no dependency and no vector database. A
document scores high when it holds the query's words often, more so when the
words are rare across documents, and long documents are not favoured for
being long. That is enough for a few hundred short documents whose
vocabulary (revenue, late, review, seller_state) matches how questions are
asked. Whether it is good enough is for the evaluation in Phase 8b to
measure, against the mode that needs no search at all.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from agent.catalog import GoldModel, metric_sql

TOKEN_RE = re.compile(r"[a-z0-9]+")
# Words that say nothing about which document is wanted.
STOP_WORDS = frozenset(
    "a an and are as at be by did do does for from has have how in is it many much of on "
    "or per that the their there this to was were what when which who with".split()
)


def tokenize(text: str) -> list[str]:
    """Lower-case words. `seller_state` gives seller and state; a plural
    also gives its singular (orders -> order), which is all the stemming
    this vocabulary needs."""
    tokens = []
    for token in TOKEN_RE.findall(text.lower()):
        if token in STOP_WORDS:
            continue
        tokens.append(token)
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            tokens.append(token[:-1])
    return tokens


@dataclass(frozen=True)
class Document:
    kind: str     # metric, dimension, table, column, convention, not_available
    id: str       # e.g. "revenue", "gold.obt_orders", "gold.obt_orders.is_late"
    title: str    # searched with extra weight
    text: str     # what the model is shown


# --------------------------------------------------------------------------
# Rendering catalog entries as text
# --------------------------------------------------------------------------

def _lines(items) -> str:
    return "\n".join(f"  - {' '.join(str(item).split())}" for item in items or [])


def render_metric(metric: dict) -> str:
    parts = [
        f"METRIC {metric['id']}: {metric['name']} ({metric['unit']})",
        f"Definition: {' '.join(metric['definition'].split())}",
        f"Grain: one row per {metric['grain']}; table {metric['from']}",
        f"Formula: {metric['expression']}",
        f"Rows that count ({metric['order_set']}): {metric['filter']}",
        f"SQL: {metric_sql(metric)}",
        f"Valid breakdowns (dimension ids): {', '.join(metric['breakdowns'])}",
    ]
    if metric.get("synonyms"):
        parts.append(f"Also called: {', '.join(metric['synonyms'])}")
    if metric.get("caveats"):
        parts.append("Caveats:\n" + _lines(metric["caveats"]))
    return "\n".join(parts)


def render_dimension(dimension: dict) -> str:
    parts = [
        f"DIMENSION {dimension['id']}: {dimension['name']}",
        f"Definition: {' '.join(dimension['definition'].split())}",
    ]
    for grain, alias in (("order", "gold.obt_orders as o"), ("item", "gold.fct_order_items as f")):
        if grain not in dimension:
            parts.append(f"With {grain}-grain metrics: not available")
            continue
        part = dimension[grain]
        line = f"With {grain}-grain metrics ({alias}): group by {' '.join(part['expression'].split())}"
        if part.get("join"):
            line += f"; needs the join: {' '.join(part['join'].split())}"
        parts.append(line)
    if dimension.get("caveats"):
        parts.append("Caveats:\n" + _lines(dimension["caveats"]))
    return "\n".join(parts)


def render_table(model: GoldModel, with_columns: bool) -> str:
    parts = [f"TABLE {model.table}: {model.description}"]
    if with_columns:
        for column in model.columns.values():
            parts.append(f"  {column.name} ({column.data_type}): {column.description}")
    else:
        parts.append("Columns: " + ", ".join(model.columns))
    return "\n".join(parts)


def build_documents(catalog: dict, models: dict[str, GoldModel]) -> list[Document]:
    documents: list[Document] = []
    for metric in catalog.get("metrics", []):
        title = " ".join([metric["id"], metric["name"], *metric.get("synonyms", [])])
        documents.append(Document("metric", metric["id"], title, render_metric(metric)))
    for dimension in catalog.get("dimensions", []):
        title = f"{dimension['id']} {dimension['name']}"
        documents.append(Document("dimension", dimension["id"], title, render_dimension(dimension)))
    if catalog.get("conventions"):
        documents.append(Document(
            "convention", "conventions", "conventions rules time money currency grain ratios",
            "CONVENTIONS\n" + _lines(catalog["conventions"]),
        ))
    if catalog.get("not_available"):
        documents.append(Document(
            "not_available", "not_available", "not available missing cannot answer",
            "NOT AVAILABLE IN GOLD (say so; do not estimate)\n" + _lines(catalog["not_available"]),
        ))
    for model in models.values():
        documents.append(Document(
            "table", model.table, f"{model.name} table", render_table(model, with_columns=False)
        ))
        for column in model.columns.values():
            documents.append(Document(
                "column", f"{model.table}.{column.name}", f"{column.name} {model.name}",
                f"COLUMN {model.table}.{column.name} ({column.data_type}): {column.description}",
            ))
    return documents


# --------------------------------------------------------------------------
# BM25
# --------------------------------------------------------------------------

class DocsIndex:
    """BM25 over the documents. k1 and b are the usual defaults."""

    K1 = 1.5
    B = 0.75
    TITLE_WEIGHT = 3   # a word in the title counts as three in the text
    # Two adjustments on top of BM25, both because the catalog is the
    # authority and a column description is only supporting detail:
    CATALOG_WEIGHT = 1.5   # a metric or dimension outranks a column that scores the same
    EXACT_ID_WEIGHT = 2.0  # "total revenue" names the metric `revenue` in full, and
    #                        only half of `item_revenue`

    def __init__(self, catalog: dict, models: dict[str, GoldModel]) -> None:
        self.catalog = catalog
        self.models = models
        self.documents = build_documents(catalog, models)
        self._term_counts = [
            Counter(tokenize(doc.title) * self.TITLE_WEIGHT + tokenize(doc.text))
            for doc in self.documents
        ]
        self._id_terms = [
            set(tokenize(doc.id)) if doc.kind in ("metric", "dimension") else None
            for doc in self.documents
        ]
        self._lengths = [sum(counts.values()) for counts in self._term_counts]
        self._average_length = sum(self._lengths) / max(len(self._lengths), 1)
        document_frequency: Counter = Counter()
        for counts in self._term_counts:
            document_frequency.update(counts.keys())
        total = len(self.documents)
        self._idf = {
            term: math.log(1 + (total - frequency + 0.5) / (frequency + 0.5))
            for term, frequency in document_frequency.items()
        }

    def search(self, query: str, limit: int = 6) -> list[Document]:
        terms = set(tokenize(query))
        scored = []
        for position, counts in enumerate(self._term_counts):
            score = 0.0
            for term in terms:
                frequency = counts.get(term)
                if not frequency:
                    continue
                norm = 1 - self.B + self.B * self._lengths[position] / self._average_length
                score += self._idf[term] * frequency * (self.K1 + 1) / (frequency + self.K1 * norm)
            if score <= 0:
                continue
            id_terms = self._id_terms[position]
            if id_terms is not None:
                score *= self.CATALOG_WEIGHT
                if id_terms <= terms:
                    score *= self.EXACT_ID_WEIGHT
            scored.append((score, position))
        # Highest score first; equal scores keep the catalog's own order.
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        return [self.documents[position] for _, position in scored[:limit]]

    # -- the two ways of giving the model the documentation ------------------

    def metric_ids(self) -> list[str]:
        return [metric["id"] for metric in self.catalog.get("metrics", [])]

    def overview(self) -> str:
        """The short map used in search mode: names only, no definitions."""
        metrics = ", ".join(self.metric_ids())
        dimensions = ", ".join(d["id"] for d in self.catalog.get("dimensions", []))
        tables = "\n".join(
            f"  {model.table}: {model.description.split('. ')[0]}." for model in self.models.values()
        )
        return (
            f"Metric ids: {metrics}\nDimension ids: {dimensions}\nTables:\n{tables}"
        )

    def full_text(self) -> str:
        """Everything, for the mode that puts the whole catalog in the instructions."""
        sections = ["CONVENTIONS\n" + _lines(self.catalog.get("conventions"))]
        sections += [render_metric(metric) for metric in self.catalog.get("metrics", [])]
        sections += [render_dimension(d) for d in self.catalog.get("dimensions", [])]
        sections.append(
            "NOT AVAILABLE IN GOLD (say so; do not estimate)\n"
            + _lines(self.catalog.get("not_available"))
        )
        sections += [render_table(model, with_columns=True) for model in self.models.values()]
        return "\n\n".join(sections)
