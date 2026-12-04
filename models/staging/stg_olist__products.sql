-- One row per product: the CURRENT version.
--
-- Same situation as stg_olist__sellers: bronze is append-only, a change batch
-- (a product "re-categorised") adds a second row for the same product_id.
-- stg_olist__product_versions holds every row, cleaned; this model keeps the
-- row that arrived last. The older versions become history in
-- int_products__versioned.
--
-- The category stays in Portuguese here. Staging only cleans what the source
-- says; the English name is joined in int_products__versioned.

with versions as (

    select * from {{ ref('stg_olist__product_versions') }}

),

current_version as (

    -- latest arrival wins; the file name breaks a tie (see stg_olist__sellers)
    select
        product_id,
        product_category_name,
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
    qualify row_number() over (
        partition by product_id
        order by _ingested_at desc, _source_file desc
    ) = 1

)

select * from current_version
