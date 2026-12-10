-- Dataset "delivered_orders": one row per order whose delivery can be
-- measured. Read from gold.obt_orders.
--
-- WHICH ORDERS COUNT (the where clause below): has_delivery_measures, which
-- is "status is delivered AND a delivery date exists". Only these orders can
-- be called late or on time. Canceled orders, and orders still on their way,
-- are not here: there is no arrival to compare with the promise.
--
-- The widgets compute:
--   measured orders            SUM(measured_order)   (the column is always 1)
--   late rate                  AVG(late_order)       (1 if late, else 0)
--   average days to deliver    AVG(days_to_deliver)
--   average days promised      AVG(days_promised)
--
-- "Late" is decided on dates: delivered on a day after the estimated
-- delivery date. delivery_delay_days is positive for late, 0 for the
-- promised day, negative for early.
--
-- review_score is here (null when the order has no review) for the chart of
-- review score against delay, which needs delivered orders only.

select
    order_id,
    purchase_date,
    customer_state,
    1 as measured_order,
    cast(is_late as int) as late_order,
    case when is_late then 'Late' else 'On time or early' end as delivery_outcome,
    days_to_deliver,
    estimated_days_to_deliver as days_promised,
    delivery_delay_days,
    -- For the distribution chart. Everything beyond 30 days either way is
    -- stacked on the end bars, so that one order 188 days late does not
    -- stretch the axis until the rest is unreadable.
    greatest(least(delivery_delay_days, 30), -30) as delay_days_capped,
    review_score
from gold.obt_orders
where has_delivery_measures
