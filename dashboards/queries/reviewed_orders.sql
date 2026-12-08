-- Dataset "reviewed_orders": one row per order that has a review. Read from
-- gold.obt_orders, where an order with several reviews already carries only
-- the one answered last, so an order is counted once.
--
-- WHICH ORDERS COUNT (the where clause below): every order with a review,
-- WHATEVER ITS STATUS. A customer whose order was canceled or never arrived
-- still gave a score, and those are the scores a business most needs to see.
-- delivery_outcome says which case each order is. 'Not delivered' means "no
-- measured delivery": canceled, unavailable, still on its way, and also the
-- few orders with status delivered but no delivery date.
--
-- The widgets compute:
--   reviewed orders   SUM(reviewed_order)   (the column is always 1)
--   average score     AVG(review_score)     (1 to 5)
--
-- A review is dated here by its order's purchase_date, like everything else
-- on the dashboard, not by the day the review was written.

select
    order_id,
    purchase_date,
    1 as reviewed_order,
    review_score,
    case
        when is_late then 'Delivered late'
        when has_delivery_measures then 'Delivered on time'
        else 'Not delivered'
    end as delivery_outcome,
    -- the same score, kept only for one group, so a tile can average it
    case when has_delivery_measures and not is_late then review_score end as review_score_on_time,
    case when is_late then review_score end as review_score_late
from gold.obt_orders
where has_review
