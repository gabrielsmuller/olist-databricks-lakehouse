-- One row per item of an order. Grain: (order_id, order_item_number).
-- Renames and casts only; the grain is already unique in bronze.
--
-- Money is decimal(10, 2), not double. A double stores 0.1 only
-- approximately, so sums of doubles drift by fractions of a cent and stop
-- reconciling with the source. A decimal is exact.

with source as (

    select * from {{ source('bronze', 'order_items') }}

),

renamed as (

    select
        -- keys
        order_id,
        -- a position within the order (1, 2, 3...), not an identifier
        cast(order_item_id as int) as order_item_number,
        product_id,
        seller_id,

        -- deadline for the seller to hand the item to the carrier
        cast(shipping_limit_date as timestamp_ntz) as shipping_limit_at,

        -- amounts in BRL
        cast(price as decimal(10, 2)) as item_price,
        cast(freight_value as decimal(10, 2)) as freight_value,

        _ingested_at

    from source

)

select * from renamed
