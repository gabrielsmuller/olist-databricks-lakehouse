-- One row per person who has placed at least one landed order.
-- Grain: customer_unique_id.
--
-- Why this model exists: customer_id is generated per order, so counting it
-- counts orders. The person is customer_unique_id (96,096 people behind
-- 99,441 customer_ids in the full dataset).
--
-- Two rules:
--
-- 1. It starts from ORDERS, not from the customers table. Bronze loads all
--    customers at once but orders month by month, so the customers table
--    also holds people whose orders have not landed yet. Driving from orders
--    keeps this model in step with the orders actually present.
--
-- 2. A person's address is the one on their MOST RECENT order. 250 people
--    used more than one zip prefix across their orders (39 of them more than
--    one state), so "the" address needs a rule; the latest one is the best
--    guess at where they live now. order_id breaks a tie between two orders
--    placed at the same second, only to keep the result deterministic.

with orders as (

    select * from {{ ref('stg_olist__orders') }}

),

customers as (

    select * from {{ ref('stg_olist__customers') }}

),

customer_orders as (

    select
        customers.customer_unique_id,
        customers.customer_zip_code_prefix,
        customers.customer_city,
        customers.customer_state,
        orders.order_id,
        orders.purchased_at
    from orders
    inner join customers
        on orders.customer_id = customers.customer_id

),

aggregated as (

    select
        customer_unique_id,

        -- max_by(a, b): the a of the row with the highest b
        max_by(customer_zip_code_prefix, struct(purchased_at, order_id))
            as customer_zip_code_prefix,
        max_by(customer_city, struct(purchased_at, order_id)) as customer_city,
        max_by(customer_state, struct(purchased_at, order_id)) as customer_state,

        count(*) as order_count,
        min(purchased_at) as first_purchased_at,
        max(purchased_at) as last_purchased_at

    from customer_orders
    group by customer_unique_id

)

select * from aggregated
