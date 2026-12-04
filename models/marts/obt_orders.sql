-- One row per order, with everything a dashboard asks about an order
-- already joined in. Grain: order_id. Every order is here, whatever its
-- status, with or without items, payment or review.
--
-- "OBT" is "one big table". The star schema (fct_order_items plus the
-- dimensions) is flexible but needs joins and care about grain. A dashboard
-- mostly asks the same few questions, so this table answers them with no
-- join at all: sales by month, delivery delays, review scores.
--
-- The trade-off: it is wide, it repeats what the star already holds, and it
-- is fixed at ORDER grain. A question about products or sellers cannot be
-- answered here (an order can have several of each, up to 5 sellers, which
-- is why no seller or product column exists); use fct_order_items for those.
--
-- SAFE TO AGGREGATE. Every number here belongs to the whole order and
-- appears once, so sum() and avg() over this table are correct as they
-- stand. Payments, items and reviews were each reduced to one row per order
-- in silver BEFORE being joined, which is what prevents double counting.
--
-- MISSING PARTS. Left joins from orders keep the orders that lack something;
-- three flags say what an order has:
--
--   has_items     false for 677 orders landed so far (775 in the full dataset)
--   has_payment   false for 1 order in the full dataset
--   has_review    false for 695 orders landed so far (768 in the full dataset)
--
-- For an order without the part, COUNTS are 0 (it has zero items: that is a
-- fact) and AMOUNTS and scores are null (there is no basket to value). The
-- difference matters for averages: avg() skips nulls, so "average order
-- value" is over orders that have items and is not dragged down by canceled
-- orders with nothing in them. Sums are the same either way.
--
-- WHICH NUMBER IS "SALES". total_order_value: item prices plus freight, what
-- the customer was charged for the goods. total_payment_value is what the
-- payment records say was paid; the two differ on a few hundred orders
-- (instalment interest, vouchers), and for orders with no items there is a
-- payment and no order value. Report sales on total_order_value and use the
-- payment columns for questions about payment methods.
--
-- ADDRESS. customer_city and customer_state are the address of THIS order,
-- so "sales by destination state" is right even for a person who moved.
-- dim_customer holds the person's latest address instead.

with orders as (

    select * from {{ ref('int_orders__delivery_metrics') }}

),

items as (

    select * from {{ ref('int_order_items__aggregated_to_orders') }}

),

payments as (

    select * from {{ ref('int_order_payments__aggregated_to_orders') }}

),

reviews as (

    select * from {{ ref('int_order_reviews__latest_per_order') }}

),

-- one row per customer_id, which is one row per order
order_customers as (

    select * from {{ ref('stg_olist__customers') }}

),

geolocation as (

    select * from {{ ref('int_geolocation__collapsed_to_zip_prefix') }}

),

dim_customer as (

    select * from {{ ref('dim_customer') }}

),

-- Every model joined here has one row per join key, so the result keeps
-- exactly one row per order (tested: row count equals the orders' count).
joined as (

    select
        orders.order_id,

        -- the customer: the per-order record, the person, and the key to
        -- dim_customer (the unknown member if the person is not there)
        orders.customer_id,
        order_customers.customer_unique_id,
        coalesce(dim_customer.customer_key, {{ unknown_key() }}) as customer_key,

        orders.order_status,

        -- when: timestamps as in the source (local time, no zone), plus the
        -- dates and the month that charts group by. The dates join to
        -- dim_date.date_day when more calendar attributes are needed.
        orders.purchased_at,
        cast(orders.purchased_at as date) as purchase_date,
        cast(trunc(orders.purchased_at, 'MM') as date) as purchase_month,
        orders.approved_at,
        orders.delivered_to_customer_at,
        case
            when orders.has_delivery_measures then cast(orders.delivered_to_customer_at as date)
        end as delivered_date,
        orders.estimated_delivery_date,

        -- delivery: the two flags and the measures from silver, unchanged.
        -- The measures are null unless has_delivery_measures, so a late rate
        -- is count_if(is_late) / count_if(has_delivery_measures).
        orders.is_delivered,
        orders.has_delivery_measures,
        orders.days_to_deliver,
        orders.estimated_days_to_deliver,
        orders.delivery_delay_days,
        orders.is_late,

        -- where this order was shipped to. City and state come from the zip
        -- prefix lookup when the prefix is in it, else as written on the
        -- order: the same rule as dim_customer.
        order_customers.customer_zip_code_prefix,
        coalesce(geolocation.geolocation_city, order_customers.customer_city) as customer_city,
        coalesce(geolocation.geolocation_state, order_customers.customer_state) as customer_state,

        -- items
        items.order_id is not null as has_items,
        cast(coalesce(items.item_count, 0) as int) as item_count,
        cast(coalesce(items.distinct_product_count, 0) as int) as distinct_product_count,
        cast(coalesce(items.distinct_seller_count, 0) as int) as distinct_seller_count,
        cast(items.total_item_price as decimal(12, 2)) as total_item_price,
        cast(items.total_freight_value as decimal(12, 2)) as total_freight_value,
        cast(items.total_order_value as decimal(12, 2)) as total_order_value,

        -- payments
        payments.order_id is not null as has_payment,
        cast(coalesce(payments.payment_count, 0) as int) as payment_count,
        cast(payments.total_payment_value as decimal(12, 2)) as total_payment_value,
        cast(payments.credit_card_payment_value as decimal(12, 2)) as credit_card_payment_value,
        cast(payments.boleto_payment_value as decimal(12, 2)) as boleto_payment_value,
        cast(payments.voucher_payment_value as decimal(12, 2)) as voucher_payment_value,
        cast(payments.debit_card_payment_value as decimal(12, 2)) as debit_card_payment_value,
        payments.primary_payment_type,
        payments.max_payment_installments,

        -- review: the one answered last when an order has several
        reviews.order_id is not null as has_review,
        cast(coalesce(reviews.review_count, 0) as int) as review_count,
        reviews.review_score,
        reviews.review_comment_message is not null as has_review_comment,
        reviews.review_answered_at,

        -- load times: one per bronze table feeding the row, and the latest
        -- of them. fct_order_items uses its own to load incrementally. This
        -- table is rebuilt in full (docs/INCREMENTAL.md says why), so here
        -- they are information: "when did this order last change".
        orders._ingested_at as _orders_ingested_at,
        items._ingested_at as _items_ingested_at,
        payments._ingested_at as _payments_ingested_at,
        reviews._ingested_at as _reviews_ingested_at,
        greatest(
            orders._ingested_at, items._ingested_at, payments._ingested_at, reviews._ingested_at
        ) as _ingested_at

    from orders
    left join order_customers
        on orders.customer_id = order_customers.customer_id
    left join dim_customer
        on order_customers.customer_unique_id = dim_customer.customer_unique_id
    left join geolocation
        on order_customers.customer_zip_code_prefix = geolocation.geolocation_zip_code_prefix
    left join items
        on orders.order_id = items.order_id
    left join payments
        on orders.order_id = payments.order_id
    left join reviews
        on orders.order_id = reviews.order_id

)

select * from joined
