-- A WARNING when a month of orders has landed without its other tables.
--
-- The loader lands a purchase month as four files, one per table: orders,
-- items, payments, reviews (ingestion/load_bronze.py). They are loaded by
-- four separate statements, so a run that stops half-way leaves a month
-- with some of its files and not the others. Nothing else notices:
--
--   * source freshness only looks at how recently each table received
--     anything, and passes;
--   * the relationships tests pass, because a missing payment file leaves
--     no payment pointing at a missing order;
--   * the models build. Orders simply look unpaid and unreviewed.
--
-- This test returns one row per (month, table) whose file is missing: a
-- month that has an orders file must have the other three.
--
-- One exception, found in the data: a month whose orders are ALL canceled
-- or unavailable can have no items, and then the loader has no items file
-- to write. 2018-10 is such a month (4 orders, all canceled, no items). An
-- items file is therefore expected only for a month with at least one order
-- that was not canceled or unavailable. Every month has payments and
-- reviews.
--
-- WARN, not error (set in the config block below). An incomplete month is
-- not wrong data. Everything built on it is correct for what has arrived,
-- and the incremental fact picks the late files up on the next run without
-- any special handling (docs/INCREMENTAL.md). A warning keeps the build
-- green and tells you to run the loader again. An error would skip every
-- model, and fix nothing.
--
-- The month is read from the file name (orders_2018-06.csv -> 2018-06).

{{ config(severity='warn') }}

with order_months as (

    select
        regexp_extract(_source_file, '_([0-9]{4}-[0-9]{2})[.]csv$', 1) as purchase_month,
        count_if(order_status not in ('canceled', 'unavailable')) > 0 as expects_items
    from {{ source('bronze', 'orders') }}
    group by 1

),

landed as (

    select distinct
        'order_items' as bronze_table,
        regexp_extract(_source_file, '_([0-9]{4}-[0-9]{2})[.]csv$', 1) as purchase_month
    from {{ source('bronze', 'order_items') }}

    union all

    select distinct
        'order_payments' as bronze_table,
        regexp_extract(_source_file, '_([0-9]{4}-[0-9]{2})[.]csv$', 1) as purchase_month
    from {{ source('bronze', 'order_payments') }}

    union all

    select distinct
        'order_reviews' as bronze_table,
        regexp_extract(_source_file, '_([0-9]{4}-[0-9]{2})[.]csv$', 1) as purchase_month
    from {{ source('bronze', 'order_reviews') }}

),

-- every month that has an orders file, once for each table it should have
expected as (

    select
        purchase_month,
        'order_items' as bronze_table
    from order_months
    where expects_items

    union all

    select
        purchase_month,
        'order_payments' as bronze_table
    from order_months

    union all

    select
        purchase_month,
        'order_reviews' as bronze_table
    from order_months

)

select
    expected.purchase_month,
    expected.bronze_table as missing_table
from expected
left join landed
    on
        expected.purchase_month = landed.purchase_month
        and expected.bronze_table = landed.bronze_table
where landed.bronze_table is null
