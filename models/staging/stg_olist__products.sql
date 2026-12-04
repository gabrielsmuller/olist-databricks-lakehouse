-- One row per product: the CURRENT version.
--
-- Same situation as stg_olist__sellers: bronze is append-only, a change batch
-- (a product "re-categorised") adds a second row for the same product_id, and
-- this model keeps the row that arrived last. Older versions stay in bronze
-- (source('bronze', 'products')), which is the full history.
--
-- The category stays in Portuguese here. Staging only cleans what the source
-- says; the English name is joined in int_products__with_category.

with source as (

    select * from {{ source('bronze', 'products') }}

),

renamed as (

    select
        product_id,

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

),

current_version as (

    -- latest arrival wins; the file name breaks a tie (see stg_olist__sellers)
    select *
    from renamed
    qualify row_number() over (
        partition by product_id
        order by _ingested_at desc, _source_file desc
    ) = 1

)

select * from current_version
