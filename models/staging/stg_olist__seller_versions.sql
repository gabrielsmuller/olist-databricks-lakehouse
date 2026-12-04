-- One row per VERSION of a seller: every row bronze holds, cleaned.
-- Grain: (seller_id, change_batch_number).
--
-- Bronze is append-only. When a change batch lands (a seller "moves"), the
-- seller gets a second row instead of an update, so seller_id repeats there.
-- That makes bronze the full history of every seller, and this model exposes
-- it: nothing is filtered out. Two models read it:
--
--   stg_olist__sellers       keeps the newest row per seller (current state)
--   int_sellers__versioned   gives each row the dates it was valid between,
--                            which is what the type 2 dimension is built on
--
-- The cleaning rules (trim, case, accents) live here and only here, so the
-- current row and the historical rows of a seller are cleaned identically.
--
-- CHANGE_BATCH_NUMBER says which load a row came from, read from the landing
-- file's name:
--
--   .../sellers.csv                      -> 0  (the first load)
--   .../sellers_changes_batch_001.csv    -> 1
--
-- regexp_extract returns the text matched by the first pair of parentheses,
-- or an empty string when the pattern does not match; nullif turns that
-- empty string into null and coalesce turns the null into 0. The number is
-- what orders a seller's versions (a seller's row in batch 2 replaces its
-- row in batch 1) and what joins a version to the date it took effect
-- (seeds/change_batches.csv).
--
-- Why the versions are ordered by batch number and not by _ingested_at: the
-- batch number is the order of the changes in the business (batch 2 comes
-- after batch 1, whatever the loader did), and it is what the effective
-- dates in the seed are attached to. _ingested_at only says when a row
-- happened to be loaded.
--
-- That does not make the project independent of load times. The
-- current-version models and the snapshots still pick "the row with the
-- latest _ingested_at", and the snapshot agreement test pairs snapshot rows
-- with bronze rows by _ingested_at. If bronze were rebuilt from the landing
-- files in one statement, every file would share one load time: the
-- dimensions would come out the same, but the existing snapshots would no
-- longer pair with bronze and that test would report differences that are
-- not real. After such a reload the snapshot tables would have to be
-- rebuilt too. A test on int_sellers__versioned checks that "highest batch
-- number" and "latest _ingested_at" name the same row for every seller.
--
-- The backslash is doubled because this is a SQL string literal: '\\d+' in
-- SQL is the regex \d+ (one or more digits).

with source as (

    select * from {{ source('bronze', 'sellers') }}

),

renamed as (

    select
        seller_id,
        coalesce(
            cast(nullif(regexp_extract(_source_file, 'changes_batch_(\\d+)', 1), '') as int),
            0
        ) as change_batch_number,

        -- text, never a number: a zip prefix can start with 0
        seller_zip_code_prefix,
        {{ strip_accents(clean_text('seller_city')) }} as seller_city,
        upper(trim(seller_state)) as seller_state,

        _ingested_at,
        _source_file

    from source

)

select * from renamed
