-- A singular test: the change batches in bronze and the rows of the seed
-- change_batches are the same set of batch numbers.
--
-- Two ways to break it, and what each would do if nothing stopped it:
--
--   1. A batch was applied to bronze and its row was NOT added to
--      seeds/change_batches.csv. The batch's versions have no effective
--      date, so their valid_from is null. Worse, the version BEFORE each of
--      them is not closed: its valid_to is computed from the next version's
--      valid_from, and with nothing to read it stays open-ended. A seller
--      with three versions would then have two that both cover today, and a
--      sale would match both. The range tests on the dimensions would fail
--      too, but as "overlap" on some sellers, which does not say what is
--      wrong. This test names the cause: "batch 2 is in bronze, not in the
--      seed".
--
--   2. A row was added to the seed for a batch that is NOT in bronze (a
--      typo in the number, or the batch was never applied). Nothing breaks,
--      but the seed then documents a change that did not happen.
--
-- Batch 0, the first load of each table, is left out: it has no seed row on
-- purpose (an id's first version starts at scd2_first_valid_from()).
--
-- A full outer join keeps the unmatched rows of BOTH sides; the where
-- clause then keeps only those. One row per batch number that is missing
-- somewhere, with a column saying where.

with bronze_batches as (

    select change_batch_number as batch_number
    from {{ ref('stg_olist__seller_versions') }}
    where change_batch_number > 0

    union distinct

    select change_batch_number as batch_number
    from {{ ref('stg_olist__product_versions') }}
    where change_batch_number > 0

),

seed_batches as (

    select batch_number
    from {{ ref('change_batches') }}

)

select
    coalesce(bronze_batches.batch_number, seed_batches.batch_number) as batch_number,
    case
        when seed_batches.batch_number is null
            then 'in bronze, missing from seeds/change_batches.csv'
        else 'in seeds/change_batches.csv, not applied to bronze'
    end as problem
from bronze_batches
full outer join seed_batches
    on bronze_batches.batch_number = seed_batches.batch_number
where
    bronze_batches.batch_number is null
    or seed_batches.batch_number is null
