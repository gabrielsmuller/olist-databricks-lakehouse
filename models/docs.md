{#
    DOC BLOCKS. A `docs` block is a named piece of Markdown that a YAML
    description can pull in with {{ doc('name') }}. Two uses here:

      * `__overview__` is special: it replaces the landing page of the docs
        site that `dbt docs generate` builds.
      * the others hold a description that would otherwise be typed out on
        many columns. The two load-metadata columns are on all nine bronze
        tables; written once here, they cannot drift apart.

    Descriptions that say something specific to one column stay inline in
    the YAML, next to the column, where you would look for them.
#}

{% docs __overview__ %}

# Olist lakehouse

A medallion lakehouse on Databricks, modelled with dbt Core, on the public
Olist e-commerce dataset (about 100,000 orders placed in Brazil from 2016 to
2018).

## The layers

| Layer | Schema | What is in it | Built by |
|-------|--------|---------------|----------|
| Bronze | `bronze` | The nine source tables exactly as they arrived, every column a string, plus `_ingested_at` and `_source_file` | `ingestion/load_bronze.py` (declared here as **sources**) |
| Silver | `silver` | `stg_olist__*`: one model per source, renamed, typed, cleaned. `int_*`: joins, aggregations and business rules | dbt, as views |
| Gold | `gold` | The star schema, `fct_order_items` with `dim_customer`, `dim_product`, `dim_seller`, `dim_date`, and the wide table `obt_orders` | dbt, as tables; the fact is incremental |

On the `dev` target the schemas are prefixed: `dev_silver`, `dev_gold`.

## Where to start

- **`obt_orders`**: one row per order with everything already joined. Start
  here for sales by month, delivery delays and review scores.
- **`fct_order_items`**: one row per item sold. Use it with the dimensions
  for anything by product, seller or category.
- **`dim_seller`, `dim_product`**: type 2 dimensions. One row per *version*
  of a seller or product; the fact's keys point at the version that was
  valid when the sale was made.

Click the blue icon at the bottom right for the lineage graph. The tests on
each model are listed on its page; they are the model's specification.

## Things to know before trusting a number

- **The seller and product changes are synthetic.** The source has one
  version of every seller and product; `ingestion/simulate_changes.py`
  invents address and category changes so that the history-tracking code has
  history to track.
- **Not every month is loaded.** The data is landed one purchase month at a
  time to exercise incremental loading. Check `max(purchase_date)` before
  reading a trend.
- **Sales** means `item_price + freight_value`. Payments are a different
  figure (instalment interest, vouchers) and are allocated to items in
  `fct_order_items.allocated_payment_value`.

The long-form documentation is in the repository's `docs/` folder.

{% enddocs %}

{% docs bronze_ingested_at %}
When the loader wrote this row to bronze (UTC): the `current_timestamp()` of
the `COPY INTO` statement that loaded its file. Every row of one file shares
it. It is a **load time**, not a business date (the sales are from 2016 to
2018; the loads are from 2026). It is what `dbt source freshness` measures
and what the incremental fact compares with its high-water marks.
{% enddocs %}

{% docs bronze_source_file %}
Volume path of the CSV file this row came from, as Databricks reports it,
for example `dbfs:/Volumes/<catalog>/bronze/landing/orders/orders_2018-05.csv`.
For the order tables the file name carries the purchase month; for sellers
and products it tells a change batch from the first load.
{% enddocs %}

{% docs staging_ingested_at %}
When the loader wrote this row to bronze (UTC), carried through unchanged. A
load time, not a business date. The incremental fact uses it to find what
arrived since its last run.
{% enddocs %}
