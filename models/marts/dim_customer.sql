-- One row per PERSON, plus one "unknown" row. Grain: customer_key.
--
-- The trap this dimension resolves: the source's customer_id is generated
-- anew for every order, so it identifies an order's customer record, not a
-- person. The person is customer_unique_id, and this dimension is keyed on
-- it. That is what makes "how many customers" and "how many came back"
-- answerable: count rows here, or filter on is_repeat_customer.
--
-- How the fact still joins, although orders only know customer_id: the fact
-- model translates customer_id to customer_unique_id through
-- stg_olist__customers (one row per customer_id, so the lookup cannot
-- multiply rows) and then picks up customer_key from this table.
--
-- ATTRIBUTES THAT VARY. A person can order from several addresses: 250
-- people in the full dataset used more than one zip prefix, 39 of them more
-- than one state. A row per person can hold only one address, so there has
-- to be a rule: this dimension shows the address on the person's MOST RECENT
-- order (decided in int_customers__unique_customers). It answers "where do
-- our customers live now". The address each order was actually shipped to is
-- kept on obt_orders (customer_city, customer_state), which is the one to
-- use for "sales by destination state". For the same reason order_count and
-- the purchase dates here describe the person, and change as orders land.
--
-- City and state follow the same rule as dim_seller: taken from the zip
-- prefix lookup when the prefix is in it (the lookup's spelling is the
-- consistent one), else as written on the order. Customer states agree with
-- the lookup everywhere; only city spellings differ.
--
-- Only people with at least one LANDED order are here, because the model
-- underneath starts from orders. So every row has order_count >= 1.

with customers as (

    select * from {{ ref('int_customers__unique_customers') }}

),

geolocation as (

    select * from {{ ref('int_geolocation__collapsed_to_zip_prefix') }}

),

-- geolocation has exactly one row per zip prefix, so this cannot multiply
joined as (

    select
        {{ dbt_utils.generate_surrogate_key(['customers.customer_unique_id']) }} as customer_key,
        customers.customer_unique_id,

        customers.customer_zip_code_prefix,
        coalesce(geolocation.geolocation_city, customers.customer_city) as customer_city,
        coalesce(geolocation.geolocation_state, customers.customer_state) as customer_state,
        customers.customer_city as customer_city_as_given,
        customers.customer_state as customer_state_as_given,

        geolocation.geolocation_zip_code_prefix is not null as has_geolocation,
        geolocation.latitude,
        geolocation.longitude,

        cast(customers.order_count as int) as order_count,
        customers.order_count > 1 as is_repeat_customer,
        cast(customers.first_purchased_at as date) as first_purchase_date,
        cast(customers.last_purchased_at as date) as last_purchase_date

    from customers
    left join geolocation
        on customers.customer_zip_code_prefix = geolocation.geolocation_zip_code_prefix

),

-- The unknown member (see macros/unknown_key.sql). order_count is 0, so that
-- sum(order_count) over the dimension still equals the number of orders.
unknown_member as (

    select
        {{ unknown_key() }} as customer_key,
        'unknown' as customer_unique_id,
        cast(null as string) as customer_zip_code_prefix,
        'unknown' as customer_city,
        'unknown' as customer_state,
        cast(null as string) as customer_city_as_given,
        cast(null as string) as customer_state_as_given,
        false as has_geolocation,
        cast(null as double) as latitude,
        cast(null as double) as longitude,
        0 as order_count,
        false as is_repeat_customer,
        cast(null as date) as first_purchase_date,
        cast(null as date) as last_purchase_date

),

unioned as (

    select * from joined
    union all
    select * from unknown_member

)

select * from unioned
