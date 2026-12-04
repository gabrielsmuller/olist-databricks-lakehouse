-- One row per payment of an order. Grain: (order_id, payment_sequence).
-- Renames and casts only; the grain is already unique in bronze.
--
-- TRAP: an order can have several payments, so this model must not be joined
-- to order items directly. Use int_order_payments__aggregated_to_orders.

with source as (

    select * from {{ source('bronze', 'order_payments') }}

),

renamed as (

    select
        -- keys
        order_id,
        cast(payment_sequential as int) as payment_sequence,

        -- attributes
        payment_type,
        cast(payment_installments as int) as payment_installments,

        -- amount in BRL; decimal so that sums are exact (see order items)
        cast(payment_value as decimal(10, 2)) as payment_value,

        _ingested_at

    from source

)

select * from renamed
