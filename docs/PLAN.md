# Olist Lakehouse: project plan

A medallion lakehouse on Databricks Free Edition, modelled with dbt Core, built on the
public "Brazilian E-Commerce Public Dataset by Olist" (Kaggle, ~100k orders, 2016 to 2018).

Two goals, equally weighted:

1. **Learning.** The owner has strong SQL and is new to dbt. Every phase must explain the
   "why" of each new concept, not only ship code.
2. **A portfolio project** that shows real data engineering practice: layered modelling,
   incremental loads, SCD2 history, tests, docs, CI and scheduling.

## Stack

| Layer | Tool | Notes |
|-------|------|-------|
| Platform, storage, compute | Databricks Free Edition | Delta tables in Unity Catalog, serverless SQL warehouse |
| Cloud | None managed directly | Free Edition is hosted by Databricks; no AWS account or bill. An S3 landing zone is a possible later extension, not part of this plan |
| Transformation | dbt Core with `dbt-databricks` | Runs locally and in CI |
| Orchestration | Databricks Jobs | Scheduled landing and `dbt build`, defined in `jobs/olist_pipeline.yml` |
| CI | GitHub Actions | `dbt build` on each pull request |
| BI | Databricks AI/BI dashboard | Lives in the workspace, no extra account. Power BI was considered and left out |

## Platform constraints (Databricks Free Edition)

- Serverless only. One SQL warehouse, capped at 2X-Small (use the pre-created starter warehouse).
- Unity Catalog is available: one workspace, one metastore. No account console.
- At most five concurrent job tasks. Outbound internet is limited to a short allowlist,
  so data arrives by upload to a Unity Catalog volume, not by download inside Databricks.
- A job can run a dbt task on serverless compute with no stored token: it checks the
  public repository out, installs dbt and reaches the package hub (tested in Phase 6).
- dbt Core runs locally and in GitHub Actions, connecting to the SQL warehouse with
  `dbt-databricks`. Personal access tokens work on Free Edition (confirmed in Phase 2)
  and are the only authentication used; the token needs write access to SQL, files and
  Unity Catalog (see `docs/SETUP.md` step 4). Browser OAuth did not work in this setup.

## Design decisions

- **Naming.** One catalog (`olist`, or `workspace` if catalogs cannot be created) with
  schemas `bronze`, `silver`, `gold`, `snapshots`. CI builds into a per-PR schema prefix.
- **Bronze arrives in slices, not one load.** The data is static, so an incremental model,
  a snapshot and source freshness would have nothing to act on. The loader therefore
  ingests orders by purchase month, stamping `_ingested_at` and `_source_file`, so new
  batches can be "landed" on demand. A small script also simulates changes to seller and
  product attributes, giving the type 2 dimensions and the snapshots real history.
- **History comes from bronze, not from a snapshot** (decided in Phase 5a). Bronze is
  append-only, so it keeps every version of a changed seller or product, and the type 2
  dimensions are derived from it. A dbt snapshot only holds what it happened to observe,
  and every environment here starts empty (a per-PR CI schema, prod's first build): a
  fresh snapshot would give one version per id and disagree with dev. Snapshots are
  still delivered, side by side, with a test that they agree with bronze.
- **Versions carry a business-effective date, not a load date.** Bronze rows are stamped
  in 2026; the sales are from 2016 to 2018. A seed (`seeds/change_batches.csv`) gives
  each change batch its effective date: the first day of the month after the latest
  purchase month landed when the batch is applied (batch 1: 2018-06-01). A change dated
  that way never touches sales already in the fact; a back-dated one needs a full
  refresh of the fact. Details in [GOLD.md](GOLD.md#history-type-2-dimensions).
- **dbt layers.** `staging` (one model per source table: rename, cast, deduplicate),
  `intermediate` (joins and business logic), `marts` (star schema plus one wide table).
- **The fact is incremental; nothing else is** (decided in Phase 5b). `fct_order_items`
  recomputes the whole orders that have a new row in bronze orders, items or payments,
  each source compared with its own high-water mark, and merges them on its key. The
  dimensions and `obt_orders` stay full rebuilds: small, dependent on all orders, and a
  rebuilt table is the reference the incremental one is checked against. A script
  proves the incremental table equal to a rebuild, row by row. Details in
  [INCREMENTAL.md](INCREMENTAL.md).
- **Star schema.** `fct_order_items` at order-item grain, with `dim_customer`,
  `dim_product`, `dim_seller`, `dim_date`, and `obt_orders` for dashboards.
  `dim_seller` and `dim_product` are type 2 (one row per version, key = hash of the id
  and `valid_from`); the fact joins on "purchase date within the version's validity".
- **Known data traps, each covered by a test:**
  - `customer_id` is per order; `customer_unique_id` is the person. `dim_customer` uses the latter.
  - `review_id` is not unique, and one order can have several reviews.
  - An order can have several payments. Joining payments to items fans out the fact, so
    payments are aggregated to order grain first.
  - Geolocation has many rows per zip prefix and must be collapsed before joining.
- **Secrets never enter the repo.** `profiles.yml` reads `env_var()`; real values live in
  local environment variables and GitHub Actions secrets, set by the owner.

## Phases

Each phase is one pull request, built by a build session and then checked by a separate
review session with fresh context. Phases run one at a time because they share files.

| # | Phase | Delivers | Concepts learned |
|---|-------|----------|------------------|
| 0 | Owner setup | Databricks account, warehouse connection details, token, Kaggle zip, empty public GitHub repo | Unity Catalog basics, how dbt authenticates |
| 1 | Scaffold | Git repo, Python venv, `dbt-databricks`, dbt project skeleton, `profiles.yml` template, SQL linting, CI skeleton | dbt project anatomy, profiles and targets |
| 2 | Bronze | Volume upload and sliced loader producing Delta tables with ingestion metadata; dbt `sources` | Delta, volumes, `COPY INTO`, sources |
| 3 | Silver | Staging and intermediate models, with generic tests | `ref`/`source`, materializations, the DAG, tests |
| 4 | Gold | Star schema and `obt_orders`, with relationship and grain tests | Dimensional modelling, surrogate keys, fan-out |
| 5a | History | Type 2 `dim_seller` and `dim_product` derived from bronze, effective dates in a seed, the fact's point-in-time join, dbt snapshots side by side | SCD2, validity ranges, effective vs load time, seeds, snapshots |
| 5b | The gaps | Incremental fact proved equal to a full rebuild, 2018-06 landed in pieces, change batch 2 captured by the snapshots, unit tests, source freshness reviewed, docs site with an exposure | `is_incremental()`, merge strategy, watermarks, late-arriving data, `on_schema_change`, unit tests, doc blocks, exposures |
| 6 | Automation | Scheduled Databricks job, defined as code, that lands the next month and builds prod; GitHub Actions running `dbt build` on each pull request | Jobs and tasks, job parameters, serverless environments, idempotent landing, CI for data, secrets and forks, slim CI with `state:modified` (explained, not added) |
| 7 | Output | AI/BI dashboard defined as code (sales by month, delivery delays, review scores), reconciled with gold; README as the project's front page, with the architecture diagram | AI/BI dashboards (datasets, widgets, filters), metric definitions, presenting a project |
| 8 | AI agent over gold | A metrics catalog and a Python agent that answers business questions from gold; then an evaluation set that measures it. Two pull requests, see [below](#phase-8-an-ai-agent-over-gold) | Tool calling, grounding a model in a semantic layer, read-only access, evaluating an agent |

**Status (8 December 2026):** phases 1 to 6 are merged; 7 is in review. The scheduled
job follows `main` with its schedule on (Mondays 09:00 UTC). `prod` (`silver`, `gold`,
`snapshots`) holds purchases through 2018-07 and change batches 1 and 2; the prod fact
(105,401 rows) was proved equal to a full rebuild. Three months (2018-08 to 2018-10)
wait in the `upstream` volume, one for each of the next three scheduled runs; no
scheduled run has happened yet. The dashboard is deployed as a draft and its headline
numbers reconcile with gold ([DASHBOARD.md](DASHBOARD.md)). The warehouse build in
GitHub Actions has still not run: the repository secrets are not set
([AUTOMATION.md](AUTOMATION.md#what-was-run-and-what-was-not)).

**Since then (10 December 2026):** Phase 7 is merged. Phase 8a (the metrics catalog
and the agent) is in review: its tools were run on the warehouse, but the agent has
not been run against the OpenAI API, because no key was available to the build
([AGENT.md](AGENT.md#what-was-run-and-what-was-not)). 8b has not started.

Phase 5 was split in two pull requests because history and incremental loading each
change how the fact is built, and each is easier to review and to study alone. 5a
rebuilds the fact in full with new keys; 5b then makes it incremental on top of stable
keys. Contracts and singular tests, first planned for Phase 5, arrived in Phase 4.

## Phase 8: an AI agent over gold

Approved by the owner on 7 December 2026, to be built after Phase 7. The question it
answers: can a language model give correct business answers from this warehouse, and
how would one know?

**What it adds that the project does not have yet:** a dependency outside Databricks.
The agent calls the OpenAI API, so it needs the `openai` Python package and an
**API key that the owner supplies** (an environment variable beside the Databricks
ones, never committed) and it costs money per question, unlike everything else here.
Nothing in phases 1 to 7 depends on it, and the pipeline runs the same without it.

Delivered in two pull requests:

| PR | Delivers |
|----|----------|
| 8a: catalog and agent | A **metrics catalog**: a YAML file with, for each metric (revenue, average order value, late-delivery rate, average review score and so on), its definition, formula, grain and the gold table it is computed from. The dashboard's definitions in [DASHBOARD.md](DASHBOARD.md#metric-definitions) are the starting point, so the agent and the dashboard cannot disagree on what "revenue" means. A **Python agent** using the OpenAI API with two tools: `run_sql`, which runs a read-only query on the gold schema through the SQL warehouse, and `search_docs`, which searches the dbt manifest (model and column descriptions) and the metrics catalog |
| 8b: evaluation | A set of 30 to 50 business questions, each with an answer verified by a SQL query on gold, and a script, run on demand, that puts the questions to the agent and reports accuracy, cost and latency |

Decided by the owner:

- **Read-only, gold only.** `run_sql` reads gold and changes nothing.
- **The evaluation is run on demand, not in CI.** It costs API calls and warehouse
  time, and a model's answers vary between runs, so it is a measurement, not a gate.

Proposed here, for the owner to confirm when Phase 8 starts:

- **How read-only is enforced** is to be decided and tested in 8a: a token limited to
  `SELECT` on the schema, a check that the statement is a single `select`, or both. A
  check in Python alone is not a security boundary. *As built in 8a:* the check in
  Python, plus a place to plug in a token that can only read
  (`DATABRICKS_AGENT_TOKEN`). No such token was created, so today the agent connects
  with the owner's read-write token and the check is all there is
  ([AGENT.md](AGENT.md#read-only-what-is-enforced-and-what-is-not)).
- **Answers should be checkable**: the agent returns the SQL it ran with its answer.
- **Search or the whole catalog in the prompt** is not assumed: the agent has both
  modes (`--context search` and `--context full`) so that 8b can measure which gives
  better answers at what cost.
- **Expected answers go stale.** The scheduled job lands a month every Monday until
  2018-10, so an expected value should be the result of its verifying SQL at
  evaluation time, not a number typed into a file.

## Working agreement

- Build sessions keep pull requests small enough to read, and write a short "why" note for
  each new concept in the PR description.
- A long-lived tutor session explains each phase and answers questions. It reads the repo
  and changes nothing.
- The owner's employer is not mentioned anywhere in the repository.
