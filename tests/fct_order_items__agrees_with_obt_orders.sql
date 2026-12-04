-- The incremental fact against the table that is rebuilt in full.
--
-- fct_order_items is the only model that keeps rows from earlier runs, so it
-- is the only one that can DRIFT: hold a row that today's data would no
-- longer produce. obt_orders is rebuilt from all of bronze on every run and
-- cannot drift. Both describe the same orders, so every order-level fact
-- they share must agree. If the fact's incremental filter ever misses a
-- change (a late payment, a re-landed order), this is where it shows.
--
-- Checked per order:
--
--   * the fact has as many rows as the order has items, and the reverse:
--     an order with items is in the fact, an order without is not;
--   * the items' values add up to the order's value;
--   * the allocated payments add up to the order's payment (null on both
--     sides when no payment has landed);
--   * the order attributes repeated on each item row (status, purchase
--     time, customer) are the order's own.
--
-- It was tried against exactly that state. In Phase 5b the items of 2018-06
-- were landed and merged before the month's payments arrived. Run against
-- the fact as it stood then (Delta time travel) and obt_orders rebuilt after
-- the payments landed, this query returns 6,160 orders: paid according to
-- obt_orders, nothing allocated in the fact.
--
-- <=> is null-safe equality: null <=> null is true, where = would give null
-- and hide the row. The full comparison, row by row against a rebuild of the
-- fact itself, is scripts/verify-incremental.ps1; this test is the cheap
-- version that runs in every build.

with fact_orders as (

    select
        order_id,
        count(*) as item_count,
        sum(item_total_value) as total_order_value,
        sum(allocated_payment_value) as allocated_payment_value,
        -- every item row of an order must carry the same order attributes;
        -- min = max says so, and then either is "the" value
        min(order_status) as order_status,
        min(purchased_at) as purchased_at,
        min(customer_key) as customer_key,
        min(order_status) <=> max(order_status)
        and min(purchased_at) <=> max(purchased_at)
        and min(customer_key) <=> max(customer_key) as attributes_are_uniform
    from {{ ref('fct_order_items') }}
    group by order_id

),

orders as (

    select * from {{ ref('obt_orders') }}

)

select
    coalesce(fact_orders.order_id, orders.order_id) as order_id,
    fact_orders.item_count as fact_item_count,
    orders.item_count as obt_item_count,
    fact_orders.total_order_value as fact_total_order_value,
    orders.total_order_value as obt_total_order_value,
    fact_orders.allocated_payment_value as fact_allocated_payment_value,
    orders.total_payment_value as obt_total_payment_value
from fact_orders
full outer join orders
    on fact_orders.order_id = orders.order_id
where
    -- an order with no items is the one legitimate "only in obt_orders" case
    not (fact_orders.order_id is null and orders.item_count = 0)
    and not coalesce(
        fact_orders.item_count = orders.item_count
        and fact_orders.total_order_value = orders.total_order_value
        and fact_orders.allocated_payment_value <=> orders.total_payment_value
        and fact_orders.order_status <=> orders.order_status
        and fact_orders.purchased_at <=> orders.purchased_at
        and fact_orders.customer_key <=> orders.customer_key
        and fact_orders.attributes_are_uniform,
        false
    )
