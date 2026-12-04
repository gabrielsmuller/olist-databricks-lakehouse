-- One row per order: the order plus its delivery measures. Grain: order_id.
-- Same rows as stg_olist__orders; nothing is filtered out.
--
-- Two flags, because "delivered" and "measurable" are not the same thing:
--
--   is_delivered            order_status = 'delivered'. Use it to COUNT
--                           delivered orders.
--   has_delivery_measures   is_delivered AND a customer delivery date
--                           exists. The measures below are filled exactly
--                           for these orders and are null for all others.
--
-- They differ for 8 orders in the full dataset: status 'delivered' with no
-- delivery date, so a duration cannot be computed. Counting delivered orders
-- by "has a measure" would lose those 8; averaging durations needs no flag at
-- all, because avg() skips nulls.
--
-- Other statuses:
--   * 6 orders are 'canceled' but carry a delivery date. A canceled order is
--     not a delivery, so both flags are false and the dates feed no measure.
--   * Orders still on their way have nothing to measure yet. There is no
--     "overdue" flag, because that needs a "today" and this data ends in 2018.
--
-- Late or on time is decided on DATES, not times. The estimate is a day
-- (midnight in the source). Comparing a delivery at 15:00 with midnight of
-- the same day would call it late, although it arrived on the promised day.

with orders as (

    select * from {{ ref('stg_olist__orders') }}

),

flagged as (

    select
        *,
        order_status = 'delivered' as is_delivered,
        order_status = 'delivered' and delivered_to_customer_at is not null
            as has_delivery_measures
    from orders

),

metrics as (

    select
        order_id,
        customer_id,
        order_status,

        purchased_at,
        approved_at,
        delivered_to_carrier_at,
        delivered_to_customer_at,
        estimated_delivery_date,

        is_delivered,
        has_delivery_measures,

        -- whole calendar days from purchase to arrival (0 = same day)
        case
            when has_delivery_measures
                then datediff(cast(delivered_to_customer_at as date), cast(purchased_at as date))
        end as days_to_deliver,

        -- days promised at purchase, for comparison with days_to_deliver
        datediff(estimated_delivery_date, cast(purchased_at as date)) as estimated_days_to_deliver,

        -- positive = days late, 0 = on the promised day, negative = days early
        case
            when has_delivery_measures
                then datediff(cast(delivered_to_customer_at as date), estimated_delivery_date)
        end as delivery_delay_days,

        case
            when has_delivery_measures
                then cast(delivered_to_customer_at as date) > estimated_delivery_date
        end as is_late,

        _ingested_at

    from flagged

)

select * from metrics
