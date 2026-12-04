-- One row per product, with its category in English: the CURRENT version.
-- Grain: product_id.
--
-- This is int_products__versioned (every version of every product, with
-- validity dates) filtered to the rows that are current. The category rule
-- lives there, once, so a product's current row and its older versions are
-- translated the same way:
--
--   product_category is always filled: the English name, else the Portuguese
--   name (2 categories have no translation), else 'unknown' (610 products
--   have no category). has_category_translation tells the cases apart.
--
-- Use this model for "what is this product now"; use int_products__versioned
-- (or dim_product in gold) for "what was it when it was sold".

with versions as (

    select * from {{ ref('int_products__versioned') }}

),

current_version as (

    select
        product_id,

        -- as in the source (Portuguese); null when the product has none
        product_category_name,
        product_category,
        has_category_translation,

        product_name_length,
        product_description_length,
        product_photos_count,
        product_weight_g,
        product_length_cm,
        product_height_cm,
        product_width_cm,

        _ingested_at,
        _source_file

    from versions
    where is_current

)

select * from current_version
