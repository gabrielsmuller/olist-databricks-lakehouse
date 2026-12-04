-- One row per seller: the CURRENT version.
--
-- Bronze is append-only. When a change batch lands (a seller "moves"), the
-- seller gets a second row instead of an update, so seller_id repeats there.
-- This model keeps, for each seller_id, the row that arrived last.
--
--   * "Last" is the highest _ingested_at. If two versions ever share one
--     (two batch files loaded by the same statement), the file name breaks
--     the tie: batch files are numbered, and 'sellers_changes_batch_001.csv'
--     sorts after 'sellers.csv'.
--   * The older versions are not lost. They stay in bronze
--     (source('bronze', 'sellers')), which is the full history. The Phase 5
--     snapshot reads THIS model: a snapshot compares "current state now" with
--     "current state at my last run", so it needs one row per id.
--
-- qualify filters on a window function, the way having filters on an
-- aggregate. It avoids a subquery around row_number().

with source as (

    select * from {{ source('bronze', 'sellers') }}

),

renamed as (

    select
        seller_id,

        -- text, never a number: a zip prefix can start with 0
        seller_zip_code_prefix,
        {{ strip_accents(clean_text('seller_city')) }} as seller_city,
        upper(trim(seller_state)) as seller_state,

        _ingested_at,
        _source_file

    from source

),

current_version as (

    select *
    from renamed
    qualify row_number() over (
        partition by seller_id
        order by _ingested_at desc, _source_file desc
    ) = 1

)

select * from current_version
