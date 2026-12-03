-- One row per order: the order plus its delivery measures. Grain: order_id.
-- Same rows as stg_olist__orders; nothing is filtered out.
--
-- Status handling. The measures are filled only when BOTH hold:
--   * order_status = 'delivered', and
--   * a customer delivery date exists.
-- Otherwise they are null, and is_delivered says which case a row is.
--   * 8 orders are 'delivered' with no delivery date: a duration cannot be
--     computed, so they are not counted as measured deliveries.
--   * 6 orders are 'canceled' but carry a delivery date: a canceled order is
--     not a delivery, so its dates do not feed the measures.
--   * Orders still on their way have nothing to measure yet. There is no
--     "overdue" flag, because that needs a "today" and this data ends in 2018.
-- Null (not 0, not false) is the right value for "does not apply": avg() and
-- count() skip nulls, so the averages cover measured deliveries only.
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
        coalesce(
            order_status = 'delivered' and delivered_to_customer_at is not null,
            false
        ) as is_delivered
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

        -- whole calendar days from purchase to arrival (0 = same day)
        case
            when is_delivered
                then datediff(cast(delivered_to_customer_at as date), cast(purchased_at as date))
        end as days_to_deliver,

        -- days promised at purchase, for comparison with days_to_deliver
        datediff(estimated_delivery_date, cast(purchased_at as date)) as estimated_days_to_deliver,

        -- positive = days late, 0 = on the promised day, negative = days early
        case
            when is_delivered
                then datediff(cast(delivered_to_customer_at as date), estimated_delivery_date)
        end as delivery_delay_days,

        case
            when is_delivered
                then cast(delivered_to_customer_at as date) > estimated_delivery_date
        end as is_late,

        _ingested_at

    from flagged

)

select * from metrics
