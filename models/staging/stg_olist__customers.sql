-- One row per customer_id. Renames and text clean-up only.
--
-- TRAP: customer_id is not a person. Olist generates a new customer_id for
-- every order, so this table is one-to-one with orders. The person is
-- customer_unique_id, which repeats when someone buys again. For "one row
-- per person" use int_customers__unique_customers.
--
-- Bronze loads this table in full, so it also holds the customer records of
-- orders that have not been landed yet. Start from orders, not from here,
-- when counting customers.

with source as (

    select * from {{ source('bronze', 'customers') }}

),

renamed as (

    select
        customer_id,
        customer_unique_id,

        -- text, never a number: a zip prefix can start with 0
        customer_zip_code_prefix,
        {{ strip_accents(clean_text('customer_city')) }} as customer_city,
        upper(trim(customer_state)) as customer_state,

        _ingested_at

    from source

)

select * from renamed
