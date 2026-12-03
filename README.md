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
set; [docs/SETUP.md](docs/SETUP.md) explains where each value comes from.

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
