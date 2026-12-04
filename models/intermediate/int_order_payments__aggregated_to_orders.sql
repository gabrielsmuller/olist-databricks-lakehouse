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

-- Step 1: one row per (order, payment type), so that several payments of the
-- same type count together.
by_type as (

    select
        order_id,
        payment_type,
        sum(payment_value) as type_payment_value,
        min(payment_sequence) as first_payment_sequence
    from payments
    group by order_id, payment_type

),

-- Step 2: the primary type is the one that paid the LARGEST SHARE of the
-- order. Two vouchers of 30 and a card of 40 make 'voucher' (60 > 40), even
-- though the card is the largest single payment. "Which method paid most of
-- this order" is the question a report asks; "which single transaction was
-- biggest" depends on how a payment happened to be split. (The two readings
-- differ on 40 orders in the full dataset.)
--
-- If two types paid exactly the same amount, the type used first wins (the
-- lower payment_sequence). No such tie exists in the full dataset; the rule
-- is there so the result cannot change from one run to the next.
primary_type as (

    select
        order_id,
        payment_type as primary_payment_type
    from by_type
    qualify row_number() over (
        partition by order_id
        order by type_payment_value desc, first_payment_sequence asc
    ) = 1

),

-- Step 3: the order totals, straight from the payment rows.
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

        count(distinct payment_type) as payment_type_count,
        max(payment_installments) as max_payment_installments,

        -- when the newest payment row of this order was loaded; lets an
        -- incremental model notice payments that arrive after their order
        max(_ingested_at) as _ingested_at

    from payments
    group by order_id

),

-- Both sides have exactly one row per order, so this join cannot multiply.
joined as (

    select
        aggregated.order_id,
        aggregated.payment_count,
        aggregated.total_payment_value,
        aggregated.credit_card_payment_value,
        aggregated.boleto_payment_value,
        aggregated.voucher_payment_value,
        aggregated.debit_card_payment_value,
        aggregated.not_defined_payment_value,
        primary_type.primary_payment_type,
        aggregated.payment_type_count,
        aggregated.max_payment_installments,
        aggregated._ingested_at
    from aggregated
    inner join primary_type
        on aggregated.order_id = primary_type.order_id

)

select * from joined
