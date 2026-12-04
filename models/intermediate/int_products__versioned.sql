-- One row per version of a product, with its category in English and the
-- dates the version was valid between. Grain: (product_id, valid_from).
-- dim_product is built on this.
--
-- VALIDITY. Exactly the logic of int_sellers__versioned, which explains it
-- in full: a product's first version starts at scd2_first_valid_from(), a
-- later version starts on its change batch's effective date (the seed
-- change_batches), each version ends where the next begins (a half-open
-- range, valid_from <= d < valid_to), and the current one ends at
-- scd2_open_valid_to().
--
-- CATEGORY. A left join to the translation table, on purpose. An inner join
-- would silently drop every product version whose category has no
-- translation, and with it that product's sales in any model built on top.
-- Two things are missing in the source:
--   * 610 products have no category at all;
--   * 2 categories (pc_gamer, portateis_cozinha_e_preparadores_de_alimentos)
--     have no row in the translation table.
--
-- product_category is always filled, so gold can group by it with no null
-- bucket: the English name, else the Portuguese name, else 'unknown'.
-- has_category_translation tells the three cases apart from real names.
--
-- The translation is applied to every version, so an old version shows the
-- English name of the category the product had THEN.
-- int_products__with_category is this model filtered to the current rows.

with versions as (

    select * from {{ ref('stg_olist__product_versions') }}

),

change_batches as (

    select * from {{ ref('change_batches') }}

),

translations as (

    select * from {{ ref('stg_olist__product_category_name_translation') }}

),

-- both joins go to a model with one row per join key, so neither can
-- multiply rows
numbered as (

    select
        versions.*,
        change_batches.effective_date,
        coalesce(
            translations.product_category_name_english,
            versions.product_category_name,
            'unknown'
        ) as product_category,
        translations.product_category_name is not null as has_category_translation,
        row_number() over (
            partition by versions.product_id
            order by versions.change_batch_number
        ) as version_number
    from versions
    left join change_batches
        on versions.change_batch_number = change_batches.batch_number
    left join translations
        on versions.product_category_name = translations.product_category_name

),

dated as (

    select
        *,
        case
            when version_number = 1 then {{ scd2_first_valid_from() }}
            else effective_date
        end as valid_from
    from numbered

),

ranged as (

    select
        product_id,
        version_number,
        valid_from,
        coalesce(
            lead(valid_from) over (partition by product_id order by version_number),
            {{ scd2_open_valid_to() }}
        ) as valid_to,
        lead(version_number) over (
            partition by product_id
            order by version_number
        ) is null as is_current,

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

        change_batch_number,
        _ingested_at,
        _source_file
    from dated

)

select * from ranged
