-- One row per VERSION of a product, plus one "unknown" row.
-- Grain: product_key.
--
-- Everything comes from int_products__versioned, which already resolved the
-- category (product_category is the English name, never null: the Portuguese
-- name for the 2 categories with no translation, 'unknown' for products that
-- have no category at all) and dated each version.
--
-- TYPE 2, as in dim_seller, which explains it in full. A re-categorised
-- product has one row per category it has had, with
--
--   valid_from <= date < valid_to      and      is_current
--
-- saying when each applied. A sale is linked to the version valid on its
-- purchase date, so sales made before a re-categorisation stay under the old
-- category and later ones go under the new. For "every sale under the
-- product's category today", filter on is_current (query in docs/GOLD.md).
--
-- product_key is a surrogate key: a hash of (product_id, valid_from), one
-- per version. product_id repeats across versions.
--
-- Do not confuse the two kinds of "unknown":
--   * product_category = 'unknown': a real product whose category is missing
--     in the source. It has a normal key and normal sales.
--   * product_key = '-1': the unknown MEMBER, for a fact row whose product_id
--     is not in this table at all. No fact row uses it today.

with product_versions as (

    select * from {{ ref('int_products__versioned') }}

),

keyed as (

    select
        {{ dbt_utils.generate_surrogate_key(['product_id', 'valid_from']) }} as product_key,
        product_id,

        valid_from,
        valid_to,
        is_current,

        product_category,
        product_category_name,
        has_category_translation,

        product_name_length,
        product_description_length,
        product_photos_count,
        product_weight_g,
        product_length_cm,
        product_height_cm,
        product_width_cm,

        -- load metadata of THIS version (when its row reached bronze, and
        -- from which file); valid_from is the business date
        _ingested_at,
        _source_file

    from product_versions

),

-- The unknown member (see macros/unknown_key.sql): valid over all of time
-- and current, like any product with a single version
unknown_member as (

    select
        {{ unknown_key() }} as product_key,
        'unknown' as product_id,
        {{ scd2_first_valid_from() }} as valid_from,
        {{ scd2_open_valid_to() }} as valid_to,
        true as is_current,
        'unknown' as product_category,
        cast(null as string) as product_category_name,
        false as has_category_translation,
        cast(null as int) as product_name_length,
        cast(null as int) as product_description_length,
        cast(null as int) as product_photos_count,
        cast(null as int) as product_weight_g,
        cast(null as int) as product_length_cm,
        cast(null as int) as product_height_cm,
        cast(null as int) as product_width_cm,
        cast(null as timestamp) as _ingested_at,
        cast(null as string) as _source_file

),

unioned as (

    select * from keyed
    union all
    select * from unknown_member

)

select * from unioned
