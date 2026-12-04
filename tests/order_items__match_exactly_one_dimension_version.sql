-- A singular test on the two type 2 dimensions, seen from the sales: every
-- sold item finds EXACTLY ONE version of its seller and exactly one version
-- of its product on its purchase date.
--
-- It does not read the fact table. It starts from the staging items and
-- their orders and counts, for each item, the dimension rows whose id
-- matches and whose validity range contains the purchase date:
--
--   0 matches   the item would fall on the unknown member: the id is missing
--               from the dimension, or its versions leave a gap
--   2 or more   the versions overlap, and the fact's join would repeat the
--               item (a fan-out)
--
-- Why have it next to the range tests on the dimensions themselves: those
-- prove that the ranges are well formed; this proves that the well-formed
-- ranges and the real purchase dates actually meet. It is also independent
-- of the fact, so if the fact's totals ever go wrong, this says whether the
-- dimensions or the fact's own join are to blame.
--
-- The joins are left joins and the count is of a dimension column, so an
-- item with no match is kept and counted as 0.

with items as (

    select * from {{ ref('stg_olist__order_items') }}

),

orders as (

    select * from {{ ref('stg_olist__orders') }}

),

dim_seller as (

    select * from {{ ref('dim_seller') }}

),

dim_product as (

    select * from {{ ref('dim_product') }}

),

dated_items as (

    select
        items.order_id,
        items.order_item_number,
        items.seller_id,
        items.product_id,
        cast(orders.purchased_at as date) as purchase_date
    from items
    inner join orders
        on items.order_id = orders.order_id

),

seller_matches as (

    select
        dated_items.order_id,
        dated_items.order_item_number,
        'seller' as dimension,
        dated_items.seller_id as natural_id,
        dated_items.purchase_date,
        count(dim_seller.seller_key) as matching_versions
    from dated_items
    left join dim_seller
        on
            dated_items.seller_id = dim_seller.seller_id
            and dated_items.purchase_date >= dim_seller.valid_from
            and dated_items.purchase_date < dim_seller.valid_to
    group by all

),

product_matches as (

    select
        dated_items.order_id,
        dated_items.order_item_number,
        'product' as dimension,
        dated_items.product_id as natural_id,
        dated_items.purchase_date,
        count(dim_product.product_key) as matching_versions
    from dated_items
    left join dim_product
        on
            dated_items.product_id = dim_product.product_id
            and dated_items.purchase_date >= dim_product.valid_from
            and dated_items.purchase_date < dim_product.valid_to
    group by all

),

unioned as (

    select * from seller_matches
    union all
    select * from product_matches

)

select *
from unioned
where matching_versions != 1
