# Olist Lakehouse

A medallion lakehouse (bronze, silver, gold) on Databricks Free Edition, modelled with
dbt Core, built on the public
[Brazilian E-Commerce dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce):
about 100k orders placed between 2016 and 2018. Raw CSVs land as Delta tables, dbt turns
them into a tested star schema, and a dashboard reads the result.

This is a work in progress. The full plan, design decisions and phases are in
[docs/PLAN.md](docs/PLAN.md). To set up your own copy, follow
[docs/SETUP.md](docs/SETUP.md).

## Quick start

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
dbt deps
dbt parse
```

`dbt parse` needs the environment variables listed in [.env.example](.env.example) to be
set; [docs/SETUP.md](docs/SETUP.md) explains where each value comes from. Authentication
is a Databricks personal access token with write access; Free Edition supports them.

## Loading the raw data (bronze)

```powershell
. .\scripts\load-env.ps1
python ingestion\load_bronze.py --through 2018-05
dbt source freshness
dbt test --select "source:*"
```

[ingestion/load_bronze.py](ingestion/load_bronze.py) uploads the Kaggle CSVs to a Unity
Catalog volume and loads them into Delta tables in the `bronze` schema with `COPY INTO`,
adding `_ingested_at` and `_source_file` to every row. Orders and the tables that hang
off them arrive one purchase month at a time, and the last months are held back on
purpose, so that later phases have new data to land.
[ingestion/simulate_changes.py](ingestion/simulate_changes.py) appends synthetic changes
to sellers and products, which gives the type 2 dimensions and the snapshots history
to record.
The tables are declared to dbt as sources in
[models/staging/_bronze__sources.yml](models/staging/_bronze__sources.yml), with tests
and freshness checks. Design, row counts and what the raw data really looks like are in
[docs/BRONZE.md](docs/BRONZE.md).

dbt then builds the silver layer in two steps. Staging models
([models/staging/](models/staging/)) rename, type and clean each bronze table, one model
per table. Intermediate models ([models/intermediate/](models/intermediate/)) apply the
rules the star schema will need: payments summed per order, one review per order, one
row per zip prefix, one row per person, delivery measures. Every model states its grain
and has tests that prove it. The model list, the rules and the reasons are in
[docs/SILVER.md](docs/SILVER.md).

The gold layer ([models/marts/](models/marts/)) is what gets queried: a star schema with
`fct_order_items` (one row per item sold) and the dimensions `dim_customer`,
`dim_product`, `dim_seller` and `dim_date`, plus `obt_orders`, one wide row per order
for dashboards. Sellers and products keep history (type 2 dimensions): a seller who
moved has one row per address, and each sale points at the version valid on its
purchase date. Tests reconcile gold with silver to the cent, and contracts fix the
column types. The diagram, the key design, the payment allocation rule, how history,
effective dates and dbt snapshots work, and example queries are in
[docs/GOLD.md](docs/GOLD.md).

The fact table is loaded **incrementally**: each run recomputes only the orders that
have new rows in bronze and merges them in, so a payment that lands a day after its
order still reaches the right rows. Months are landed by the scheduled job (see
[Automation](#automation)); 2018-07 arrived that way, and 2018-08 to 2018-10 are
staged for it. By hand, on `dev`, landing the next month and building is:

```powershell
python ingestion\load_bronze.py --from 2018-08 --through 2018-08 --skip-dimensions
dbt build
```

A month landed from the PC is not landed again by the job: it finds the month's files
in bronze, checks their row counts and moves on to the next one.

`scripts\verify-incremental.ps1` proves that the incrementally loaded table equals a
rebuild from scratch, by row count and by a checksum of every row; it was run after each
step of landing June 2018 in pieces, and on `prod` after the job landed July (105,401
rows, none different). Unit tests pin the logic that real data cannot
(rounding, date boundaries, the incremental branch), and `dbt docs generate` builds a
browsable documentation site with lineage down to the planned dashboard. All of this is
explained in [docs/INCREMENTAL.md](docs/INCREMENTAL.md).

## Automation

Two things run without a command being typed, both explained in
[docs/AUTOMATION.md](docs/AUTOMATION.md):

- **A scheduled Databricks job**, defined in
  [jobs/olist_pipeline.yml](jobs/olist_pipeline.yml) and deployed with
  `python scripts\deploy_job.py`. Each run lands the next held-back month into bronze
  from inside the workspace, checks source freshness and runs `dbt build` on the `prod`
  target. It stores no token: the code comes from this public repository and Databricks
  signs the run in as the job's owner.
- **CI on every pull request** ([.github/workflows/ci.yml](.github/workflows/ci.yml)):
  parse and lint, then `dbt build` twice on the warehouse in schemas of the pull
  request's own, which are dropped afterwards.

The job is deployed and has landed 2018-07 into prod; the warehouse half of CI has
not run yet, because the repository secrets are not set. The page above says exactly
what was tested and what was not.

## Where things get built

Every target reads the same raw tables in the `bronze` schema. What differs is where
dbt writes:

| Target | Used by | Staging and intermediate | Marts | Snapshots |
|--------|---------|--------------------------|-------|-----------|
| `prod` | Scheduled job | `silver` | `gold` | `snapshots` |
| `dev` (default), `dev_oauth` | Local work | `dev_silver` | `dev_gold` | `dev_snapshots` |
| `ci` | Pull requests | `ci_pr<n>_silver` | `ci_pr<n>_gold` | `ci_pr<n>_snapshots` |

Only `prod` writes the bare medallion names; every other target, including any added
later, gets a prefix. Local work is prefixed even though this is a one-person project,
so that an unfinished change cannot overwrite the tables the dashboard reads. The rule
lives in [macros/generate_schema_name.sql](macros/generate_schema_name.sql).

## Data licence

The Olist dataset is published on Kaggle under CC BY-NC-SA 4.0. It is not included in
this repository.
