-- A singular test: a query that returns the rows breaking a rule. Zero rows
-- means the test passes.
--
-- The rule: a later change batch takes effect on a later date.
--
-- The versions of a seller or product are ordered by batch number, and each
-- version ends where the next begins (int_sellers__versioned). If batch 2
-- were dated on or before batch 1, a seller changed by both would get a
-- version that ends before, or exactly when, it starts: an empty range that
-- no sale can match, and (on equal dates) the same surrogate key twice.
--
-- lag() reads the previous row in batch order; the first batch has no
-- previous row and is compared with the date every first version starts on.

with batches as (

    select
        batch_number,
        effective_date,
        coalesce(
            lag(effective_date) over (order by batch_number),
            {{ scd2_first_valid_from() }}
        ) as previous_effective_date
    from {{ ref('change_batches') }}

)

select *
from batches
where effective_date <= previous_effective_date
