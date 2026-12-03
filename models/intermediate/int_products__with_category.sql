-- One row per product, with its category in English. Grain: product_id.
--
-- A left join, on purpose. An inner join would silently drop every product
-- whose category has no translation, and with it that product's sales in any
-- model built on top. Two things are missing in the source:
--   * 610 products have no category at all;
--   * 2 categories (pc_gamer, portateis_cozinha_e_preparadores_de_alimentos)
--     have no row in the translation table.
--
-- product_category is always filled, so gold can group by it with no null
-- bucket: the English name, else the Portuguese name, else 'unknown'.
-- has_category_translation tells the three cases apart from real names.

with products as (

    select * from {{ ref('stg_olist__products') }}

),

translations as (

    select * from {{ ref('stg_olist__product_category_name_translation') }}

),

joined as (

    select
        products.product_id,

        -- as in the source (Portuguese); null when the product has none
        products.product_category_name,
        coalesce(
            translations.product_category_name_english,
            products.product_category_name,
            'unknown'
        ) as product_category,
        translations.product_category_name is not null as has_category_translation,

        products.product_name_length,
        products.product_description_length,
        products.product_photos_count,
        products.product_weight_g,
        products.product_length_cm,
        products.product_height_cm,
        products.product_width_cm,

        products._ingested_at,
        products._source_file

    from products
    left join translations
        on products.product_category_name = translations.product_category_name

)

select * from joined
