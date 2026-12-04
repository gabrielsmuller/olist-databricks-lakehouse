-- One row per VERSION of a product: every row bronze holds, cleaned.
-- Grain: (product_id, change_batch_number).
--
-- Same idea as stg_olist__seller_versions: bronze is append-only, a change
-- batch (a product "re-categorised") adds a second row for the same
-- product_id, and this model exposes all of them. stg_olist__products keeps
-- the newest row per product; int_products__versioned adds validity dates.
--
-- change_batch_number is read from the landing file's name: 0 for the first
-- load (products.csv), 1 for products_changes_batch_001.csv, and so on. See
-- stg_olist__seller_versions for how the expression works and why the batch
-- number, not _ingested_at, orders the versions.
--
-- The category stays in Portuguese here. Staging only cleans what the source
-- says; the English name is joined in int_products__versioned.

with source as (

    select * from {{ source('bronze', 'products') }}

),

renamed as (

    select
        product_id,
        coalesce(
            cast(nullif(regexp_extract(_source_file, 'changes_batch_(\\d+)', 1), '') as int),
            0
        ) as change_batch_number,

        -- null for 610 products in the source
        {{ clean_text('product_category_name') }} as product_category_name,

        -- the source spells these two "lenght"
        cast(product_name_lenght as int) as product_name_length,
        cast(product_description_lenght as int) as product_description_length,
        cast(product_photos_qty as int) as product_photos_count,

        -- package measurements, whole numbers in the source
        cast(product_weight_g as int) as product_weight_g,
        cast(product_length_cm as int) as product_length_cm,
        cast(product_height_cm as int) as product_height_cm,
        cast(product_width_cm as int) as product_width_cm,

        _ingested_at,
        _source_file

    from source

)

select * from renamed
