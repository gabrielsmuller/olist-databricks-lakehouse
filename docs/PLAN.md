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
| Orchestration | Databricks Jobs | Scheduled `dbt build` |
| CI | GitHub Actions | `dbt build` on each pull request |
| BI | Databricks AI/BI dashboard | Lives in the workspace, no extra account. Power BI was considered and left out |

## Platform constraints (Databricks Free Edition)

- Serverless only. One SQL warehouse, capped at 2X-Small (use the pre-created starter warehouse).
- Unity Catalog is available: one workspace, one metastore. No account console.
- At most five concurrent job tasks. Outbound internet is limited to a short allowlist,
  so data arrives by upload to a Unity Catalog volume, not by download inside Databricks.
- dbt Core runs locally and in GitHub Actions, connecting to the SQL warehouse with
  `dbt-databricks`. Personal access tokens work on Free Edition (confirmed in Phase 2)
  and are the only authentication used; the token needs write access to SQL, files and
  Unity Catalog (see `docs/SETUP.md` step 4). Browser OAuth did not work for the owner's
  Google sign-in.

## Design decisions

- **Naming.** One catalog (`olist`, or `workspace` if catalogs cannot be created) with
  schemas `bronze`, `silver`, `gold`, `snapshots`. CI builds into a per-PR schema prefix.
- **Bronze arrives in slices, not one load.** The data is static, so an incremental model,
  a snapshot and source freshness would have nothing to act on. The loader therefore
  ingests orders by purchase month, stamping `_ingested_at` and `_source_file`, so new
  batches can be "landed" on demand. A small script also simulates changes to seller and
  product attributes, giving the SCD2 snapshot real history to capture.
- **dbt layers.** `staging` (one model per source table: rename, cast, deduplicate),
  `intermediate` (joins and business logic), `marts` (star schema plus one wide table).
- **Star schema.** `fct_order_items` at order-item grain, with `dim_customer`,
  `dim_product`, `dim_seller`, `dim_date`, and `obt_orders` for dashboards.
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
| 5 | The gaps | Incremental fact, SCD2 snapshots, singular and unit tests, source freshness, docs site | `is_incremental()`, merge strategy, snapshots, contracts |
| 6 | Automation | Scheduled Databricks job; GitHub Actions running `dbt build` on each pull request | Jobs, CI for data, slim CI with `state:modified` |
| 7 | Output | Dashboard (sales by month, delivery delays, review scores); README with architecture diagram | AI/BI dashboards, presenting a project |
## Working agreement

- Build sessions keep pull requests small enough to read, and write a short "why" note for
  each new concept in the PR description.
- A long-lived tutor session explains each phase and answers questions. It reads the repo
  and changes nothing.
- The owner's employer is not mentioned anywhere in the repository.
