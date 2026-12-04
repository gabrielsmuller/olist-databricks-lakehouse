-- One row per (review_id, order_id). Renames, casts and text clean-up only.
--
-- TRAP: neither review_id nor order_id is unique here. The same review can be
-- attached to several orders and an order can have several reviews. No rows
-- are removed in staging, because none is a duplicate: every
-- (review_id, order_id) pair appears once. Choosing ONE review per order is a
-- business rule, so it lives in int_order_reviews__latest_per_order.

with source as (

    select * from {{ source('bronze', 'order_reviews') }}

),

renamed as (

    select
        -- keys
        review_id,
        order_id,

        cast(review_score as int) as review_score,

        -- Free text keeps its case and inner line breaks (it is content, not
        -- a code). Whitespace at either end is removed, line breaks
        -- included, and a comment that is only whitespace becomes null so
        -- that "no comment" has one representation.
        {{ trim_whitespace('review_comment_title') }} as review_comment_title,
        {{ trim_whitespace('review_comment_message') }} as review_comment_message,

        -- when the survey was sent: a day (the source time is always 00:00
        -- or 01:00), so it is a date
        cast(review_creation_date as date) as review_sent_date,
        cast(review_answer_timestamp as timestamp_ntz) as review_answered_at,

        _ingested_at

    from source

)

select * from renamed
