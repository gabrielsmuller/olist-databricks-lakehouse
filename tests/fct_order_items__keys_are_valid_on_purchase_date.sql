-- A singular test on the fact's point-in-time join: seller_key and
-- product_key must point at the version of the right seller or product that
-- was VALID ON THE PURCHASE DATE.
--
-- It starts from the stored fact rows and follows each key into its
-- dimension, with a plain equality join, as any report would. A row is
-- returned (= a failure) when the dimension row it reaches
--
--   * belongs to a different seller or product than the item names, or
--   * was not valid on the day of the purchase.
--
-- Why the other tests are not enough. The join in fct_order_items has two
-- parts, "the id matches" and "the purchase date is inside the version's
-- range", and there are two ways to get the second part wrong:
--
--   1. Leave it out. Every sale of a seller with two versions is then
--      repeated, once per version. The row count and unique-key tests catch
--      that too.
--   2. Replace it with "is_current". Nothing is repeated, every count and
--      every total still matches, and every key exists in the dimension. But
--      all past sales now sit on the seller's present address: history is
--      gone, quietly. ONLY this test catches that.
--
-- It was tried both ways on the landed data (docs/GOLD.md has the numbers).
--
-- Rows on the unknown member are skipped: the unknown member stands for "no
-- such seller", so its id cannot match, and its range covers all dates. The
-- warning-level test on the fact reports them.

with fact as (

    select * from {{ ref('fct_order_items') }}

),

dim_seller as (

    select * from {{ ref('dim_seller') }}

),

dim_product as (

    select * from {{ ref('dim_product') }}

),

wrong_seller_version as (

    select
        fact.order_item_key,
        'seller' as dimension,
        fact.seller_id as natural_id,
        fact.purchase_date,
        dim_seller.seller_id as dimension_natural_id,
        dim_seller.valid_from,
        dim_seller.valid_to
    from fact
    inner join dim_seller
        on fact.seller_key = dim_seller.seller_key
    where
        fact.seller_key != {{ unknown_key() }}
        and (
            fact.seller_id != dim_seller.seller_id
            or fact.purchase_date < dim_seller.valid_from
            or fact.purchase_date >= dim_seller.valid_to
        )

),

wrong_product_version as (

    select
        fact.order_item_key,
        'product' as dimension,
        fact.product_id as natural_id,
        fact.purchase_date,
        dim_product.product_id as dimension_natural_id,
        dim_product.valid_from,
        dim_product.valid_to
    from fact
    inner join dim_product
        on fact.product_key = dim_product.product_key
    where
        fact.product_key != {{ unknown_key() }}
        and (
            fact.product_id != dim_product.product_id
            or fact.purchase_date < dim_product.valid_from
            or fact.purchase_date >= dim_product.valid_to
        )

)

select * from wrong_seller_version
union all
select * from wrong_product_version
