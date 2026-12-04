-- One row per seller: the CURRENT version.
--
-- Bronze is append-only. When a change batch lands (a seller "moves"), the
-- seller gets a second row instead of an update, so seller_id repeats there.
-- stg_olist__seller_versions holds every one of those rows, cleaned. This
-- model keeps, for each seller_id, the row that arrived last.
--
--   * "Last" is the highest _ingested_at. If two versions ever share one
--     (two batch files loaded by the same statement), the file name breaks
--     the tie: batch files are numbered, and 'sellers_changes_batch_001.csv'
--     sorts after 'sellers.csv'.
--   * The older versions are not lost: they are in
--     stg_olist__seller_versions, and int_sellers__versioned turns them into
--     the history the type 2 dimension shows.
--   * The dbt snapshot (snapshots/_snapshots.yml) reads THIS model: a
--     snapshot compares "current state now" with "current state at my last
--     run", so it needs one row per id.
--
-- The columns are listed, not select *, so that this model keeps exactly the
-- columns it had before the versions model existed.
--
-- qualify filters on a window function, the way having filters on an
-- aggregate. It avoids a subquery around row_number().

with versions as (

    select * from {{ ref('stg_olist__seller_versions') }}

),

current_version as (

    select
        seller_id,
        seller_zip_code_prefix,
        seller_city,
        seller_state,
        _ingested_at,
        _source_file
    from versions
    qualify row_number() over (
        partition by seller_id
        order by _ingested_at desc, _source_file desc
    ) = 1

)

select * from current_version
