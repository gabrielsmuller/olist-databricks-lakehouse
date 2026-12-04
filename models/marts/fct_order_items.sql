-- One row per item of an order. Grain: (order_id, order_item_number).
--
-- A fact table records events that can be measured: here, "this item was
-- sold". Its columns are keys to the dimensions (who, what, when), a few
-- attributes of the order itself, and MEASURES, the numbers reports add up.
--
-- GRAIN. The grain is what one row stands for, and everything else follows
-- from it. Item grain was chosen because it is the finest the source offers:
-- sales can be summed by product, seller or category, which a table with one
-- row per order could not do (an order can hold several products from
-- several sellers).
--
-- NO FAN-OUT. Every join below goes to a model with exactly one row per join
-- key (each is tested unique), so no join can add rows. The tests on this
-- model prove it: the row count equals the staging item count, and the price
-- and freight totals equal the staging totals to the cent.
--
-- ORDERS WITH NO ITEMS have no row here: there is no item to describe. They
-- are 677 of the orders landed so far (775 in the full dataset), mostly unavailable
-- or canceled. They are all in obt_orders, with item_count = 0.
--
-- ORDER-LEVEL VALUES. A value that belongs to the whole order is repeated on
-- every item row if it is simply joined in, and a sum then counts it once
-- per item. So:
--
--   * Delivery measures and the review score are NOT here. They are in
--     obt_orders, one row per order, where averaging them is correct. To
--     analyse them by product or seller, join this table to obt_orders on
--     order_id and decide consciously how an order with three items counts.
--   * The payment IS here, but ALLOCATED: split across the order's items, so
--     that the pieces add back to exactly what was paid (see below).
--
-- KEYS. customer_key, product_key and seller_key are read FROM the
-- dimensions, by joining on the natural id, and not re-computed here. The
-- dimension alone decides what its key is. The natural ids are carried as
-- well, so a row can always be traced without a join.
--
-- VERSIONS (the "point-in-time" join). dim_seller and dim_product are type 2
-- dimensions: a seller who moved, or a product that was re-categorised, has
-- one row per version, each valid for a range of dates. A sale must point at
-- the version that was in force WHEN IT WAS MADE, so the join to those two
-- dimensions has two parts:
--
--     the natural id matches
--     AND valid_from <= purchase date < valid_to
--
-- The versions of an id cover every date exactly once (tested on the
-- dimensions), so the second part picks exactly one row and the join still
-- cannot add rows. Leave it out and every sale of a changed seller would be
-- repeated once per version; replace it with "is_current" and nothing would
-- be repeated, but every past sale would silently move to the seller's
-- present address. tests/fct_order_items__keys_are_valid_on_purchase_date.sql
-- fails in both cases.
--
-- Once stored, the key says everything: a query joins fact to dimension on
-- seller_key = seller_key and needs no date logic.
--
-- A natural id with no match in its dimension gets the unknown member's key
-- instead of a null, so the row stays in every total (macros/unknown_key.sql).
-- It does not happen today; a test warns if it ever does.
--
-- INCREMENTAL. This is the one model in the project that is not rebuilt from
-- scratch on every run. The first build (or any run with --full-refresh)
-- creates the table from all of bronze. Every later run computes only the
-- orders that something new has arrived for, and MERGES them into the table.
-- docs/INCREMENTAL.md is the long version; the short one:
--
--   * is_incremental() is true when the table already exists and the run is
--     not a --full-refresh. The Jinja blocks guarded by it are simply left
--     out of the SQL on a first build, so the same file is both queries.
--   * WHAT IS NEW is decided per source table. Orders, items and payments are
--     each loaded by their own statement at their own time (docs/BRONZE.md),
--     so each is compared with its own high-water mark, read from this table:
--     "items loaded after the newest item load already in here", and so on.
--   * WHOLE ORDERS are recomputed, never single rows. The payment is split
--     across all items of an order, so a payment that arrives late changes
--     the allocation on item rows that are already stored.
--   * MERGE on order_item_key: a recomputed row that is already in the table
--     replaces it, a new one is inserted. Nothing is ever deleted, and
--     nothing needs to be: bronze is append-only, so an order cannot lose an
--     item or a payment.
--   * on_schema_change = 'fail'. A column added to this file would otherwise
--     be filled for new rows and null for old ones, and the table would no
--     longer equal a full rebuild. With 'fail' dbt stops before writing and
--     asks for a deliberate `--full-refresh`.
--
--   * ROWS ON THE UNKNOWN MEMBER are recomputed on every run, new bronze
--     rows or not. A row can be stored with '-1' because its dimension had
--     not seen the customer, product or seller yet (see below), and nothing
--     new would ever arrive to bring that order back. Re-selecting it lets
--     the next run repair it.
--
-- Always build this model together with what it reads
-- (`dbt build`, or `--select +fct_order_items`). The dimensions are tables,
-- and the fact reads whatever they hold when it runs. Built alone, before
-- the dimensions have seen the new data, it stores:
--
--   * the unknown member's key for a customer, product or seller the
--     dimension does not have yet. The next run repairs it (last point
--     above), and until then a test warns.
--   * a real but OUTDATED version key, for a sale made after a seller moved
--     when dim_seller does not have the new version yet. Nothing repairs
--     that one: the row looks complete, and no later run revisits it.
--     tests/fct_order_items__keys_are_valid_on_purchase_date.sql fails, and
--     the cure is a --full-refresh.

{{
    config(
        materialized='incremental',
        incremental_strategy='merge',
        unique_key='order_item_key',
        on_schema_change='fail'
    )
}}

with

{% if is_incremental() %}

    -- The high-water marks: for each of the three sources, the newest load
    -- time that already reached this table (`this` in Jinja is the table as it
    -- stands before this run).
    --
    -- Why read them from the target and not from the clock or a control
    -- table: a mark moves only when rows really arrive here. If a run fails,
    -- nothing was merged, the marks have not moved, and the next run picks
    -- the same rows up again. The worst a stale mark can do is repeat work;
    -- it cannot skip any.
    --
    -- max() ignores nulls and returns null on an empty column, and a
    -- comparison with null selects nothing, hence the coalesce to a date
    -- before any load.
    loaded_through as (

        select
            coalesce(max(_orders_ingested_at), timestamp '1900-01-01') as orders_ingested_at,
            coalesce(max(_items_ingested_at), timestamp '1900-01-01') as items_ingested_at,
            coalesce(max(_payments_ingested_at), timestamp '1900-01-01') as payments_ingested_at
        from {{ this }}

    ),

    -- Every order that has a new row in ANY of the three sources. `union
    -- distinct` (not `union all`) removes the duplicates: a freshly landed month
    -- appears in all three lists.
    --
    -- Reviews are not in the list on purpose: no column of this table comes
    -- from a review, so a new review cannot change any row here. (obt_orders
    -- has the review columns, and is rebuilt in full.)
    --
    -- `>` and not `>=`: one COPY INTO stamps all its rows with one time and
    -- commits them together, so rows carrying the mark's own time are
    -- already here.
    changed_orders as (

        select order_id
        from {{ ref('int_orders__delivery_metrics') }}
        where _ingested_at > (select loaded_through.orders_ingested_at from loaded_through)

        union distinct

        select order_id
        from {{ ref('stg_olist__order_items') }}
        where _ingested_at > (select loaded_through.items_ingested_at from loaded_through)

        union distinct

        select order_id
        from {{ ref('int_order_payments__aggregated_to_orders') }}
        where _ingested_at > (select loaded_through.payments_ingested_at from loaded_through)

        union distinct

        -- Orders already stored with the unknown member's key in any of the
        -- three dimension keys. No bronze row is new for them, so the three
        -- lists above would never bring them back; this one does, and the
        -- joins below look the dimensions up again. If the dimension now has
        -- the row, the key is repaired. If it still has not, the same '-1'
        -- is written again, which is also what a full rebuild would store.
        -- The price is one read of three columns of this table per run, and
        -- today it returns nothing.
        select order_id
        from {{ this }}
        where {{ unknown_key() }} in (customer_key, product_key, seller_key)

    ),

{% endif %}

-- All items of the orders to (re)compute. This is the only place the
-- incremental filter is applied: everything below starts from these rows
-- and reaches orders, payments and dimensions through joins on their keys,
-- so restricting the items restricts the whole query.
items as (

    select * from {{ ref('stg_olist__order_items') }}
    {% if is_incremental() %}
        where order_id in (select changed_orders.order_id from changed_orders)
    {% endif %}

),

orders as (

    select * from {{ ref('int_orders__delivery_metrics') }}

),

payments as (

    select * from {{ ref('int_order_payments__aggregated_to_orders') }}

),

-- customer_id -> customer_unique_id: one row per customer_id
order_customers as (

    select * from {{ ref('stg_olist__customers') }}

),

dim_customer as (

    select * from {{ ref('dim_customer') }}

),

dim_product as (

    select * from {{ ref('dim_product') }}

),

dim_seller as (

    select * from {{ ref('dim_seller') }}

),

-- PAYMENT ALLOCATION, step 1: each item's weight within its order.
--
-- The rule: an item receives the share of the order's payment that its own
-- value (price + freight) is of the order's value. An item worth 30 in an
-- order worth 100 gets 30% of whatever was paid.
--
-- cumulative_item_value is a running total in item order: for items worth
-- 30, 30 and 40 it is 30, 60, 100. It is what makes the rounding exact in
-- the next steps.
item_weights as (

    select
        *,
        item_price + freight_value as item_total_value,
        sum(item_price + freight_value) over (partition by order_id) as order_items_value,
        sum(item_price + freight_value) over (
            partition by order_id
            order by order_item_number
            rows between unbounded preceding and current row
        ) as cumulative_item_value,
        row_number() over (partition by order_id order by order_item_number) as item_position,
        count(*) over (partition by order_id) as order_item_count
    from items

),

-- Step 2: how much of the order's payment has been handed out once this
-- item has had its share, rounded to cents. For the LAST item of an order
-- the share is exactly 1, so this is exactly the order's payment.
--
-- Rounding each item's own share instead would lose or invent cents:
-- 100.00 over three equal items is 33.33 three times, 99.99 in all.
--
-- payments has one row per order, so the join cannot multiply rows. It is a
-- left join: an order with no payment row keeps its items, with nulls.
--
-- If an order's items were all worth 0 the division would fail, so such an
-- order is split evenly instead (item 2 of 4 reaches 2/4). No such order
-- exists; the guard keeps the model from breaking if one arrives.
item_cumulative_payments as (

    select
        item_weights.*,
        payments._ingested_at as _payments_ingested_at,
        round(
            payments.total_payment_value
            * case
                when item_weights.order_items_value = 0
                    then
                        cast(item_weights.item_position as decimal(10, 2))
                        / item_weights.order_item_count
                else item_weights.cumulative_item_value / item_weights.order_items_value
            end,
            2
        ) as cumulative_payment_value
    from item_weights
    left join payments
        on item_weights.order_id = payments.order_id

),

-- Step 3: an item's allocation is the cumulative amount after it MINUS the
-- cumulative amount after the item before it (lag() reads the previous row;
-- the first item has none, hence the coalesce to 0):
--
--   cumulative share    1/3      2/3      3/3
--   rounded cumulative  33.33    66.67    100.00
--   allocated           33.33    33.34    33.33
--
-- Whatever the rounding does in the middle, the pieces add up to the last
-- cumulative amount, which is the order's payment: each intermediate amount
-- is added once and subtracted once. And no piece can be negative, because
-- the cumulative amount never goes down.
--
-- The subtraction must use the previous row's ALREADY ROUNDED amount. An
-- earlier version of this model recomputed the previous share with a second
-- formula; the two differed in their last decimal place, one order in
-- 80,000 landed on a different side of a half cent, and the singular test
-- on this model caught a total that was 0.01 off.
item_shares as (

    select
        *,
        cumulative_payment_value - coalesce(
            lag(cumulative_payment_value) over (
                partition by order_id
                order by order_item_number
            ),
            0
        ) as allocated_payment_value
    from item_cumulative_payments

),

joined as (

    select
        -- surrogate key of the fact row: a hash of the two columns that make
        -- up the grain, so tests and joins have a single column to use
        {{ dbt_utils.generate_surrogate_key([
            'item_shares.order_id',
            'item_shares.order_item_number'
        ]) }} as order_item_key,

        -- degenerate dimensions: identifiers of the order that have no
        -- dimension table of their own, because everything else known about
        -- an order is already a column here or in obt_orders
        item_shares.order_id,
        item_shares.order_item_number,

        -- keys to the dimensions
        coalesce(dim_customer.customer_key, {{ unknown_key() }}) as customer_key,
        coalesce(dim_product.product_key, {{ unknown_key() }}) as product_key,
        coalesce(dim_seller.seller_key, {{ unknown_key() }}) as seller_key,

        -- role-playing date keys, all pointing at dim_date.date_day.
        -- delivered_date is filled only for orders that are delivered AND
        -- have a delivery date (has_delivery_measures in silver); it is null
        -- for everything still on its way, canceled or never shipped. Null is
        -- the honest value: "not delivered" is not a calendar day.
        cast(orders.purchased_at as date) as purchase_date,
        case
            when orders.has_delivery_measures then cast(orders.delivered_to_customer_at as date)
        end as delivered_date,
        orders.estimated_delivery_date,

        -- natural ids, kept for tracing and for reaching a seller's or
        -- product's CURRENT version (join on the id where is_current)
        order_customers.customer_unique_id,
        item_shares.product_id,
        item_shares.seller_id,

        -- attributes of the order, repeated on each of its items. Safe to
        -- filter and group by; they are not numbers, so they cannot be summed.
        orders.order_status,
        orders.purchased_at,
        item_shares.shipping_limit_at,

        -- additive measures: correct under any sum, by any dimension
        item_shares.item_price,
        item_shares.freight_value,
        cast(item_shares.item_total_value as decimal(10, 2)) as item_total_value,

        -- The item's share of what was paid for the order; see the three
        -- allocation steps above. The items of an order add up to the
        -- order's payment exactly.
        --
        -- Null when the order has no payment row (1 order in the full
        -- dataset): nothing was recorded, which is not the same as 0 paid.
        cast(item_shares.allocated_payment_value as decimal(10, 2)) as allocated_payment_value,

        -- WATERMARKS for the incremental load. A row here is built from
        -- three bronze tables, and each is loaded by its own statement at
        -- its own time, so there is one load time per table. The maximum of
        -- each column is that source's high-water mark (see loaded_through
        -- at the top). _ingested_at is the latest of the three, a
        -- convenience for "when did this row last change"; greatest() skips
        -- nulls.
        item_shares._ingested_at as _items_ingested_at,
        orders._ingested_at as _orders_ingested_at,
        item_shares._payments_ingested_at,
        greatest(
            item_shares._ingested_at, orders._ingested_at, item_shares._payments_ingested_at
        ) as _ingested_at

    from item_shares
    -- Left joins throughout: an item must never disappear because something
    -- it points to is missing. Every item has an order, a product and a
    -- seller today (tested on bronze); the not_null tests on this model
    -- would catch a missing order.
    left join orders
        on item_shares.order_id = orders.order_id
    left join order_customers
        on orders.customer_id = order_customers.customer_id
    left join dim_customer
        on order_customers.customer_unique_id = dim_customer.customer_unique_id
    -- The two versioned dimensions: natural id AND the purchase date within
    -- the version's validity range. The range is half-open (the day a new
    -- version starts belongs to the new version), hence >= and <. The
    -- comparison is between dates: the purchase timestamp is cast first, so
    -- a sale at 23:59 on the last day of a version still belongs to it.
    left join dim_product
        on
            item_shares.product_id = dim_product.product_id
            and cast(orders.purchased_at as date) >= dim_product.valid_from
            and cast(orders.purchased_at as date) < dim_product.valid_to
    left join dim_seller
        on
            item_shares.seller_id = dim_seller.seller_id
            and cast(orders.purchased_at as date) >= dim_seller.valid_from
            and cast(orders.purchased_at as date) < dim_seller.valid_to

)

select * from joined
