# Olist Lakehouse

A small but complete data platform on **Databricks Free Edition**, modelled with
**dbt Core**, on the public
[Brazilian E-Commerce dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)
(about 100,000 orders, 2016 to 2018). Raw CSVs are landed month by month as Delta
tables, dbt turns them into a tested star schema with type 2 history and an
incrementally loaded fact, a scheduled Databricks job lands the next month and
rebuilds everything every week, GitHub Actions checks each pull request, and a
dashboard defined as code reads the result. A small agent answers questions in plain
language from the same tables, by writing SQL that a check in its own code limits to
reading gold.
Everything but that agent runs on the free tier, with no cloud account and no bill. The documentation says where each figure was measured,
and lists what was *not* verified next to what was.

## Architecture

```mermaid
flowchart TD
    zip["Kaggle zip<br/>9 CSV files"]

    subgraph pc["Owner's PC"]
        loader["load_bronze.py<br/>first load, month slices"]
        stage["stage_upstream.py<br/>held-back months"]
        sim["simulate_changes.py<br/>changed sellers and products,<br/>appended as new rows"]
    end

    subgraph dbx["Databricks Free Edition: Unity Catalog, one serverless SQL warehouse"]
        upstream[("volume<br/>bronze.upstream")]
        landing[("volume<br/>bronze.landing")]
        bronze[("bronze<br/>9 append-only Delta tables<br/>_ingested_at, _source_file")]

        subgraph job["Scheduled job: Mondays 09:00 UTC"]
            land["task 1: land_next_month.py<br/>one month, counts checked"]
            build["task 2: dbt build, target prod"]
        end

        subgraph dbt["dbt project"]
            seed["seed: change_batches<br/>effective date of each change batch"]
            staging["staging: 11 views<br/>rename, cast, clean"]
            inter["intermediate: 9 models<br/>one row per order, person, version"]
            marts[("gold<br/>fct_order_items (incremental)<br/>dim_customer, dim_seller, dim_product,<br/>dim_date, obt_orders")]
            snaps[("snapshots<br/>snap_sellers, snap_products")]
        end

        dash["AI/BI dashboard<br/>sales, delivery, reviews"]
    end

    subgraph ai["Agent (optional, on the PC)"]
        catalog["metrics catalog<br/>metrics/catalog.yml"]
        agent["agent/<br/>search_docs, run_sql:<br/>one SELECT, gold only"]
        llm["OpenAI API"]
    end

    subgraph gh["GitHub"]
        repo["this repository"]
        ci["Actions on each pull request<br/>parse, lint, unit tests,<br/>dbt build into ci_prN_* schemas<br/>(N = pull request number)"]
    end

    zip --> loader --> landing
    zip --> stage --> upstream
    sim --> landing
    upstream --> land --> landing
    landing -- "COPY INTO" --> bronze
    land --> build
    bronze --> staging --> inter --> marts
    seed --> inter
    staging --> snaps
    build -. runs .-> dbt
    marts --> dash
    marts -- "read-only SQL" --> agent
    catalog --> agent
    dbt -. "manifest: descriptions" .-> agent
    agent <--> llm
    repo -. "job checks out main" .-> job
    repo --> ci
    ci -. "builds and drops its own schemas" .-> dbt
```

## The layers

| Layer | Schema (prod) | What it does | Details |
|-------|---------------|--------------|---------|
| **Bronze** | `bronze` | The CSVs as they are, every column a string, plus `_ingested_at` and `_source_file`. Append-only, loaded with `COPY INTO` from a Unity Catalog volume, one file per purchase month | [BRONZE.md](docs/BRONZE.md) |
| **Silver: staging** | `silver` | One view per bronze table: names, types, text cleaning, the newest row per seller and product | [SILVER.md](docs/SILVER.md) |
| **Silver: intermediate** | `silver` | The rules the star needs, each bringing a table to a stated grain: payments summed per order, one review per order, one row per zip prefix, one row per person, delivery measures, seller and product versions | [SILVER.md](docs/SILVER.md) |
| **Gold** | `gold` | A star schema (`fct_order_items` at order-item grain, four dimensions, two of them type 2) and `obt_orders`, one wide row per order for dashboards. Contracts fix the column types | [GOLD.md](docs/GOLD.md) |
| **Snapshots** | `snapshots` | dbt's own type 2 tables for sellers and products, kept beside the bronze-derived history and tested against it | [GOLD.md](docs/GOLD.md#dbt-snapshots-and-why-the-dimensions-are-not-built-on-them) |
| **Output** | (workspace) | A three-page AI/BI dashboard on gold, committed as JSON and SQL | [DASHBOARD.md](docs/DASHBOARD.md) |
| **Agent** | (reads `gold`) | A metrics catalog and a Python agent that answers questions with SQL on gold | [AGENT.md](docs/AGENT.md) |

`prod` holds, on 8 December 2026, purchases through 2018-07:

| Table | Rows |
|-------|-----:|
| `bronze.orders` / `order_items` / `order_payments` / `order_reviews` | 92,909 / 105,401 / 97,168 / 92,718 |
| `gold.fct_order_items` | 105,401 |
| `gold.obt_orders` | 92,909 |
| `gold.dim_customer` / `dim_seller` / `dim_product` / `dim_date` | 89,820 / 3,136 / 33,012 / 1,827 |

Three more months (2018-08 to 2018-10) are staged and land on the next three Mondays,
so these counts are a snapshot, not a constant.

## What is worth a closer look

**A static dataset made to behave like a feed.** Loaded in one go, a Kaggle export
gives an incremental model, a snapshot and a freshness check nothing to react to. The
loader cuts orders by purchase month, sends items, payments and reviews with their
order, and holds the last months back; a second script appends changed versions of
sellers and products. Landing can also be done table by table, which is how late data
was simulated: orders first, items later, payments last.
[BRONZE.md](docs/BRONZE.md#why-slices)

**Type 2 history derived from bronze, dated in business time.** Bronze is append-only,
so it already holds every version of a changed seller or product; `dim_seller` and
`dim_product` are built from it, with `valid_from` and `valid_to` taken from a seed of
effective dates, not from load timestamps (the rows were loaded in 2026, the sales are
from 2018). The fact finds its keys with a range join on the purchase date, so a sale
is reported with the attributes in force when it was made. dbt snapshots are delivered
too, with the reasons they are not the source: a snapshot starts empty in every new
environment and dates versions by load time. One test exists only to catch the bug no
total reveals, a type 2 dimension joined on `is_current`.
[GOLD.md](docs/GOLD.md#history-type-2-dimensions)

**An incremental fact proved equal to a rebuild.** `fct_order_items` recomputes whole
orders that have a new row in bronze orders, items *or* payments, each source against
its own high-water mark, and merges them. When June 2018 was landed in three pieces,
the payment step inserted nothing and updated 7,078 rows: exactly the items that had
been waiting for their payment. After every step a script compared the incremental
table with one built from scratch, by row count and a checksum of every row, and it
was repeated on prod after the job landed July: 105,401 rows, 0 different.
[INCREMENTAL.md](docs/INCREMENTAL.md#the-proof)

**Landing guards.** The job's first task counts every staged file already in bronze
against a manifest before choosing what to land, stops on any mismatch, and is never
retried, so a half-landed month cannot be built on or loaded twice. Its
month-picking logic has unit tests that run in CI. The deploy script refuses a
schedule that is on while the job follows a branch other than `main`.
[AUTOMATION.md](docs/AUTOMATION.md#landing-inside-the-workspace)

**CI that builds on the warehouse, in schemas of the pull request's own.** Every pull
request is parsed, linted and unit-tested without credentials; a second job runs
`dbt build` twice into `ci_pr<n>_silver`, `_gold` and `_snapshots` (the second run
exercises the fact's incremental branch) and drops them. Forks never see a secret,
and the macro that drops schemas refuses any prefix outside its allow-list (`ci...` and `verify...`). That second
job is written and has been rehearsed locally but **has not yet run on GitHub**; see
[the limits](#limits-and-what-was-not-verified).
[AUTOMATION.md](docs/AUTOMATION.md#ci-on-pull-requests)

**No secret and no workspace detail in the repository.** `profiles.yml` reads
environment variables, the job stores no token (Databricks signs its run in as the
owner and checks the code out from this public repository), and the deploy scripts
look ids up at run time and mask them in what they print.

**Fan-out handled on purpose.** An order has several items and several payments;
joining the two multiplies money. Payments are summed per order first, then allocated
to items by a rule that loses no cent, and a test checks it order by order.
The dashboard follows the same discipline: order-level numbers from the order-grain
table, product cuts from the item-grain fact, and the two reconciled.
[GOLD.md](docs/GOLD.md#rules-and-why), [DASHBOARD.md](docs/DASHBOARD.md#the-datasets)

### Tests

A `dbt build` runs 406 nodes: 26 models, 1 seed, 2 snapshots, **367 data tests**,
**9 unit tests** and the dashboard's exposure (which builds nothing). The counts below
come from `dbt ls --resource-type test`, grouped by what the test proves:

| Kind | Tests | Count |
|------|-------|------:|
| Grain and keys | `not_null` (197), `unique` (30), `unique_combination_of_columns` (13) | 240 |
| Referential integrity | `relationships` | 28 |
| Value rules | `expression_is_true` (18), `accepted_values` (11), `accepted_range` (9) | 38 |
| Reconciliation between layers | `sum_matches` (18), `equal_rowcount` (8), `row_count_matches` (3) | 29 |
| Type 2 history | `mutually_exclusive_ranges` (4), `validity_covers_all_time` (4), `is_latest_version_of` (4), `snapshot_agrees_with_versions` (2) | 14 |
| Loading | `one_load_per_source_file` | 9 |
| Calendar | `sequential_values` | 1 |
| Singular tests (one SQL file each, in [tests/](tests/)) | allocation adds up, fact agrees with `obt_orders`, keys valid on the purchase date, and five more | 8 |
| **Data tests** | | **367** |
| Unit tests (logic on made-up rows) | payment allocation rounding, range-join boundaries, the incremental filter | 9 |

75 of the data tests are on the bronze sources, so bad raw data stops a build before
any model is rebuilt. Two tests are warnings by design; the rest fail the build. Six
of the generic tests are this project's own ([tests/generic/](tests/generic/)).

## The dashboard

Three pages on `gold`: **sales** (revenue, orders, average order value, by month,
product category and customer state), **delivery delays** (late rate, days to deliver
against days promised, the distribution of days late, by state) and **review scores**
(distribution, average by month, and score against delay), with one date filter. It is
defined in [dashboards/](dashboards/) and deployed with
[scripts/deploy_dashboard.py](scripts/deploy_dashboard.py).

With purchases through 2018-07 and the date filter cleared: 14,738,387.06 BRL of
revenue on 91,777 orders (average 160.59); 6.81% of 90,119 delivered orders arrived
late; reviews average 4.08, 4.28 when delivered on time and 2.22 when late. (The
filter opens on January 2017 onwards, which leaves out 329 early orders and moves
these figures slightly.) Each of these was reconciled with a plain query on gold, and [DASHBOARD.md](docs/DASHBOARD.md) gives the metric
definitions, including how canceled and undelivered orders are treated in each.

The dashboard is deployed as a draft and has not been published; screenshots are not
in the repository yet ([why, and how to add them](docs/DASHBOARD.md#screenshots-for-the-readme)).

## The agent

```powershell
python -m agent "Which month had the highest revenue?"
```

A language model (through the OpenAI API) is given two tools and a set of rules. The
tools: **`search_docs`**, which looks up the [metrics catalog](metrics/catalog.yml)
and the dbt descriptions of the gold tables, and **`run_sql`**, which runs one
`SELECT` on `gold`. The rules: every number in an answer comes from a query result,
metrics are computed as the catalog defines them, and a question gold cannot answer
is answered with "it cannot". The result carries the answer together with every
statement that ran, the rows it returned, tokens, estimated cost and timings, so an
answer can be checked by reading the SQL.

The catalog holds 15 metrics and 10 dimensions, written from the dashboard's
definitions, and a test compares every table and column it names with the dbt
manifest and its filters with the dashboard's queries. `run_sql` parses each statement and
refuses anything but a single `SELECT` on gold tables; **that check is a seat belt,
not a security boundary** (the agent still connects with the owner's read-write
token), and [AGENT.md](docs/AGENT.md#read-only-what-is-enforced-and-what-is-not)
says what would make it one.

The catalog's formulas and the SQL check were run against the real warehouse, and
the search on the real catalog. **The
agent itself has not yet been run against the real API**: no API key was available
when it was built, so its loop is tested only against a stand-in for the model, and
there is no measured accuracy or cost. An evaluation with verified answers is the
next pull request (Phase 8b).

## Reproduce it

It takes a free Databricks account, the Kaggle zip and Python 3.11.
[docs/SETUP.md](docs/SETUP.md) is the step-by-step checklist: account, token,
environment variables, first load, CI secrets, the job. In short:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
dbt deps
```

```powershell
. .\scripts\load-env.ps1
python ingestion\load_bronze.py --through 2018-05
python ingestion\simulate_changes.py --batch 1
python ingestion\simulate_changes.py --batch 2
dbt build
```

That gives the `dev` schemas. The two change batches are needed: the seed of
effective dates lists them, and a test fails while bronze and the seed disagree. `prod`, which the dashboard reads, is built by the scheduled job. Stage the held-back
months for it, starting with the month right after `--through`, deploy the job and
start one run, then deploy the dashboard:

```powershell
python ingestion\stage_upstream.py --from 2018-06
python scripts\deploy_job.py --run next
python scripts\deploy_dashboard.py
```

`--run next` lands the first staged month and builds `silver`, `gold` and
`snapshots`; `--run none` builds them without landing anything. Deploying the job
without `--run` only creates it, paused. The careful order, with a dry run of the
landing first, is in [AUTOMATION.md](docs/AUTOMATION.md#first-deployment).

This short path was assembled from the phases as they were run, one after another, on
one workspace. It has not been replayed end to end on an empty one.

Where each target writes:

| Target | Used by | Staging and intermediate | Marts | Snapshots |
|--------|---------|--------------------------|-------|-----------|
| `prod` | Scheduled job | `silver` | `gold` | `snapshots` |
| `dev` (default) | Local work | `dev_silver` | `dev_gold` | `dev_snapshots` |
| `ci` | Pull requests | `ci_pr<n>_silver` | `ci_pr<n>_gold` | `ci_pr<n>_snapshots` |

Only `prod` writes the bare names; every other target gets a prefix
([macros/generate_schema_name.sql](macros/generate_schema_name.sql)), so unfinished
work cannot overwrite what the dashboard reads.

## Limits, and what was not verified

- **It is a learning and portfolio project on 100,000 orders.** Nothing here was
  tested at a volume where partitioning, clustering or warehouse sizing matter, and
  the incremental fact saves seconds, not money. The techniques are the point.
- **The "feed" is simulated.** Months are landed from files staged in advance, and
  the seller and product changes are synthetic, with effective dates chosen by a
  rule. There is no real upstream system, no streaming, no schema drift.
- **The warehouse build in GitHub Actions has not run.** The repository secrets are
  not set, so that job skips with a warning. The same two builds passed locally
  against empty schemas (405 of 406 nodes pass, the exposure is a no-op), but the
  workflow itself, its log masking and its cleanup-on-close are untested on GitHub.
- **No scheduled run has happened yet.** The job has run when started by hand,
  including the landing of 2018-07; the schedule was switched on on 8 December 2026
  and its first Monday is still ahead. The last three months, one of which has no
  items file, have not been landed.
- **The dashboard has not been seen on screen** by the build that wrote it. Its
  queries ran and its numbers reconcile, but layout and formats are unverified, and
  it is an unpublished draft.
- **Free Edition switches compute off** when a daily quota is used up, without
  saying what the quota is. It happened once during the build and cleared by itself
  ([AUTOMATION.md](docs/AUTOMATION.md#free-edition-can-switch-compute-off)).
- **Authentication is a personal access token** belonging to the owner. Fine for one
  person; a team would give the pipeline an identity of its own.
- **dbt's docs site is generated locally and not published.**
- **The agent has never talked to the real model API.** Its tools were exercised on
  the warehouse and its loop against a fake client; whether the API accepts its
  requests, and how often its answers are right, is unmeasured
  ([AGENT.md](docs/AGENT.md#what-was-run-and-what-was-not)).

Each document ends with its own "what was run and what was not" for its phase.

## Map of the docs

| Document | Read it for |
|----------|-------------|
| [docs/PLAN.md](docs/PLAN.md) | The plan, the design decisions, the phases and what comes next (evaluating the agent) |
| [docs/SETUP.md](docs/SETUP.md) | Setting up your own copy, step by step |
| [docs/BRONZE.md](docs/BRONZE.md) | Volumes, `COPY INTO`, the monthly slices, the traps in the raw data |
| [docs/SILVER.md](docs/SILVER.md) | Staging and intermediate models, the cleaning rules and why |
| [docs/GOLD.md](docs/GOLD.md) | The star schema, keys, payment allocation, type 2 history, snapshots, example queries |
| [docs/INCREMENTAL.md](docs/INCREMENTAL.md) | The incremental fact, late-arriving data, the proof against a rebuild, unit tests |
| [docs/AUTOMATION.md](docs/AUTOMATION.md) | The scheduled job, landing guards, CI, secrets, Free Edition's limits |
| [docs/DASHBOARD.md](docs/DASHBOARD.md) | The dashboard as code, metric definitions, reconciliation with gold |
| [docs/AGENT.md](docs/AGENT.md) | The metrics catalog, the agent and its two tools, what "read-only" does and does not guarantee |

The older documents describe the state at the end of their phase and say so at the
top; where a figure there differs from this page, this page and the newest document
are the current ones.

## Data licence

The Olist dataset is published on Kaggle under CC BY-NC-SA 4.0. It is not included in
this repository.
