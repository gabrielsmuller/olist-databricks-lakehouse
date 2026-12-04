-- One row per product, plus one "unknown" row. Grain: product_key.
--
-- Everything comes from int_products__with_category, which already resolved
-- the category: product_category is the English name, never null (the
-- Portuguese name for the 2 categories with no translation, 'unknown' for
-- products that have no category at all).
--
-- product_key is a surrogate key, a hash of product_id, for the reasons set
-- out in dim_seller: today there is one row per product showing its CURRENT
-- category (type 1), and Phase 5 will add history, at which point product_id
-- repeats and the key becomes a hash of (product_id, valid_from). The fact's
-- product_key column does not change.
--
-- Consequence of "current" to keep in mind until then: every sale of a
-- product, old or new, is reported under the category the product has NOW.
-- 30 products were re-categorised by the simulated change batch.
--
-- Do not confuse the two kinds of "unknown":
--   * product_category = 'unknown': a real product whose category is missing
--     in the source. It has a normal key and normal sales.
--   * product_key = '-1': the unknown MEMBER, for a fact row whose product_id
--     is not in this table at all. No fact row uses it today.

with products as (

    select * from {{ ref('int_products__with_category') }}

),

keyed as (

    select
        {{ dbt_utils.generate_surrogate_key(['product_id']) }} as product_key,
        product_id,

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

        -- load metadata of the product's current version ("updated at")
        _ingested_at,
        _source_file

    from products

),

-- The unknown member (see macros/unknown_key.sql)
unknown_member as (

    select
        {{ unknown_key() }} as product_key,
        'unknown' as product_id,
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
