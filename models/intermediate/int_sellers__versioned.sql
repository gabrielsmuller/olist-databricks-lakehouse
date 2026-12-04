-- One row per version of a seller, with the dates the version was valid
-- between. Grain: (seller_id, valid_from). dim_seller is built on this.
--
-- This is where bronze's append-only rows become HISTORY: a "type 2 slowly
-- changing dimension" (SCD2) keeps a row per version of a thing and says
-- when each version applied, so that a sale can be reported with the
-- attributes its seller had on the day of the sale.
--
-- THE RANGE. A version is valid for dates d with
--
--     valid_from <= d < valid_to
--
-- (a half-open range: the start is included, the end is not). A version ends
-- on the very date the next one starts, so the ranges of a seller touch
-- without overlapping and without a gap, and every date belongs to exactly
-- one version. With "between valid_from and valid_to", which includes both
-- ends, a sale on the day of a change would match two versions and be
-- counted twice.
--
-- WHERE THE DATES COME FROM. Not from _ingested_at: that is when the row
-- reached bronze (December 2026), years after the last sale.
--
--   * A seller's FIRST version starts at scd2_first_valid_from(), a date
--     before any sale: the address is taken as true for as long as we know.
--     This is decided by position (the seller's lowest batch number), not by
--     "batch 0", so a seller who first appears in a later batch is also
--     covered from the beginning.
--   * A LATER version starts on its change batch's effective date, read from
--     the seed change_batches (seeds/_seeds.yml explains how the date is
--     chosen).
--   * valid_to is the next version's valid_from; lead() reads the next row.
--     The current version has no next row and gets scd2_open_valid_to()
--     (9999-12-31, "not ended"; macros/scd2_dates.sql says why not null).
--
-- valid_from and valid_to are DATES, not timestamps, on purpose. The
-- dimension's key is a hash of seller_id and valid_from, taken over the
-- value written as text, and a timestamp's text depends on the session's
-- time zone. A date's does not.
--
-- The left join to the seed cannot multiply rows (batch_number is unique
-- there) and cannot drop a version. But a batch in bronze with NO row in the
-- seed does damage twice: its own versions get a null valid_from, and the
-- version before each of them is not closed, because lead() finds a null
-- where the next start date should be and the coalesce turns that into
-- "open-ended". A seller with three versions would then have two that both
-- cover today. tests/change_batches__match_bronze_batches.sql fails on it
-- and names the missing batch; the not_null test on valid_from and the
-- range tests would fail as well.
--
-- TWO DEFINITIONS OF "CURRENT". Here the current version is the one with the
-- highest batch number. stg_olist__sellers and the snapshot pick the row
-- with the latest _ingested_at instead. They agree as long as batches are
-- loaded in order, which the change script enforces. If a batch file were
-- ever loaded after a higher-numbered one, they would name different rows.
-- Both are kept on purpose: the batch number is the business order of the
-- changes and is what the effective dates hang on, while a snapshot can only
-- work from an "updated at" column. A test on this model
-- (is_latest_version_of, restricted to is_current) fails if they disagree
-- for any seller.

with versions as (

    select * from {{ ref('stg_olist__seller_versions') }}

),

change_batches as (

    select * from {{ ref('change_batches') }}

),

numbered as (

    select
        versions.*,
        change_batches.effective_date,
        row_number() over (
            partition by versions.seller_id
            order by versions.change_batch_number
        ) as version_number
    from versions
    left join change_batches
        on versions.change_batch_number = change_batches.batch_number

),

dated as (

    select
        *,
        case
            when version_number = 1 then {{ scd2_first_valid_from() }}
            else effective_date
        end as valid_from
    from numbered

),

ranged as (

    select
        seller_id,
        version_number,
        valid_from,
        coalesce(
            lead(valid_from) over (partition by seller_id order by version_number),
            {{ scd2_open_valid_to() }}
        ) as valid_to,

        -- the current version is the one nothing has replaced
        lead(version_number) over (
            partition by seller_id
            order by version_number
        ) is null as is_current,

        seller_zip_code_prefix,
        seller_city,
        seller_state,

        change_batch_number,
        _ingested_at,
        _source_file
    from dated

)

select * from ranged
