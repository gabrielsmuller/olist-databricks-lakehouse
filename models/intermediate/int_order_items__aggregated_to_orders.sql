-- One row per order that has at least one item. Grain: order_id.
--
-- Order-level totals of the items, for the wide orders table in gold. The
-- item-grain fact table reads stg_olist__order_items directly; this model is
-- for when the question is about orders ("average basket value").
--
-- Not every order is here: 775 orders in the full dataset have no items
-- (mostly unavailable or canceled). Join with a left join from orders.

with items as (

    select * from {{ ref('stg_olist__order_items') }}

),

aggregated as (

    select
        order_id,

        count(*) as item_count,
        count(distinct product_id) as distinct_product_count,
        count(distinct seller_id) as distinct_seller_count,

        sum(item_price) as total_item_price,
        sum(freight_value) as total_freight_value,
        sum(item_price) + sum(freight_value) as total_order_value,

        -- when the newest item row of this order was loaded
        max(_ingested_at) as _ingested_at

    from items
    group by order_id

)

select * from aggregated
