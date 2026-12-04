-- One row per Portuguese category name, with its English name.
-- A lookup table: 71 rows, loaded once.

with source as (

    select * from {{ source('bronze', 'product_category_name_translation') }}

),

renamed as (

    select
        -- cleaned with the same macro as stg_olist__products, so the two join
        {{ clean_text('product_category_name') }} as product_category_name,
        {{ clean_text('product_category_name_english') }} as product_category_name_english,

        _ingested_at

    from source

)

select * from renamed
