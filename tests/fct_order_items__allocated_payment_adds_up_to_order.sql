-- A SINGULAR test: one SQL file in tests/, checking one specific rule. Like
-- every dbt test it selects the rows that BREAK the rule, so no rows back
-- means it passed. (The tests listed in .yml files are generic tests: the
-- same kind of query, written once with parameters and reused.)
--
-- The rule: for every order that has items, the payment allocated to its
-- items adds up to exactly what was paid for the order. Not approximately:
-- to the cent, order by order.
--
-- This is the proof that the allocation in fct_order_items neither loses nor
-- invents money. It would fail if the rounding were done per item (three
-- items of 33.33 for a payment of 100.00), if a join in the fact multiplied
-- rows, or if an item were dropped.
--
-- An order with items and no payment row must have nothing allocated, and
-- the other way round. <=> is null-safe equality: null <=> null is true,
-- null <=> 10 is false, where = would give null for both and hide the row.

with allocated as (

    select
        order_id,
        sum(allocated_payment_value) as allocated_payment_value
    from {{ ref('fct_order_items') }}
    group by order_id

),

payments as (

    select
        order_id,
        total_payment_value
    from {{ ref('int_order_payments__aggregated_to_orders') }}

)

select
    allocated.order_id,
    allocated.allocated_payment_value,
    payments.total_payment_value
from allocated
left join payments
    on allocated.order_id = payments.order_id
where not (allocated.allocated_payment_value <=> payments.total_payment_value)
