-- One row per order that has at least one review. Grain: order_id.
--
-- The rule: when an order has several reviews, keep the one the customer
-- ANSWERED LAST.
--
-- Why: 547 orders in the full dataset have two or three reviews, and for 202
-- of them the scores differ, so the choice changes the numbers. The latest
-- answer is the customer's final word on the order. Averaging was rejected
-- because it invents a score nobody gave (3.5) and cannot carry a comment.
--
-- No two reviews of one order share an answer time in the full dataset. The
-- two extra sort keys exist only so that the result would stay deterministic
-- if that ever changed: without them the warehouse could pick a different row
-- on each run.
--
-- A review_id can still appear on more than one row here, because the same
-- review can be attached to several orders. That is fine: the grain is the
-- order. Never count reviews by counting rows of this model.
--
-- Orders with no review (768 in the full dataset) are absent: left join.

with reviews as (

    select * from {{ ref('stg_olist__order_reviews') }}

),

ranked as (

    select
        *,
        count(*) over (partition by order_id) as review_count,
        row_number() over (
            partition by order_id
            order by review_answered_at desc, review_sent_date desc, review_id desc
        ) as recency_rank
    from reviews

),

latest as (

    select
        order_id,
        review_id,
        review_score,
        review_comment_title,
        review_comment_message,
        review_sent_date,
        review_answered_at,

        -- how many reviews the order has in total (1 for almost all)
        review_count,

        _ingested_at

    from ranked
    where recency_rank = 1

)

select * from latest
