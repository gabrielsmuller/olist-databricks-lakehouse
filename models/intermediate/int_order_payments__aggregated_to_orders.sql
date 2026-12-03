-- One row per order that has at least one payment. Grain: order_id.
--
-- Why this model exists: an order can have several payments (a voucher plus a
-- card, for example; up to 29). Joining payments straight to order items
-- repeats every item once per payment: 3 items x 2 payments = 6 rows, and
-- both the item prices and the payment values are then counted twice. This is
-- called a fan-out. Summing payments to one row per order FIRST makes the
-- later join one-to-one with orders, so nothing can multiply.
--
-- Not every order is here: one order in the full dataset has no payment row.
-- Join with a left join from orders.

with payments as (

    select * from {{ ref('stg_olist__order_payments') }}

),

aggregated as (

    select
        order_id,

        count(*) as payment_count,
        sum(payment_value) as total_payment_value,

        -- one column per payment type, so the split survives the aggregation
        sum(case when payment_type = 'credit_card' then payment_value else 0 end)
            as credit_card_payment_value,
        sum(case when payment_type = 'boleto' then payment_value else 0 end)
            as boleto_payment_value,
        sum(case when payment_type = 'voucher' then payment_value else 0 end)
            as voucher_payment_value,
        sum(case when payment_type = 'debit_card' then payment_value else 0 end)
            as debit_card_payment_value,
        sum(case when payment_type = 'not_defined' then payment_value else 0 end)
            as not_defined_payment_value,

        -- The type that paid the largest share of the order. max_by(a, b)
        -- returns the a of the row with the highest b. The struct makes the
        -- choice deterministic when two payments are equal: the higher value
        -- wins, then the earlier payment (lower sequence, hence the minus).
        max_by(payment_type, struct(payment_value, -payment_sequence))
            as primary_payment_type,
        count(distinct payment_type) as payment_type_count,

        max(payment_installments) as max_payment_installments,

        -- when the newest payment row of this order was loaded; lets an
        -- incremental model notice payments that arrive after their order
        max(_ingested_at) as _ingested_at

    from payments
    group by order_id

)

select * from aggregated
