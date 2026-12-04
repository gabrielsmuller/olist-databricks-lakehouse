-- One row per order. Renames and casts only: no rows are removed, because
-- order_id is already unique in bronze (tested on the source).
--
-- Timestamps become timestamp_ntz ("no time zone"). The CSV holds local
-- wall-clock times with no zone, and bronze was sliced by the month written in
-- that text. A plain `timestamp` on Databricks is an instant that is displayed
-- in the session's time zone, so a session set to another zone would show (and
-- group) orders placed near midnight in a different day or month.
-- timestamp_ntz stores exactly what the file says and cannot shift.
--
-- Two tests back this up, and they prove different things (see the .yml):
-- one checks that no conversion was applied here (the month of purchased_at
-- equals the month in the landing file name); the other checks that the
-- column type really is timestamp_ntz, which is what protects later readers.
--
-- cast() to a timestamp or date is strict on a SQL warehouse (ANSI mode): a
-- malformed value raises an error instead of silently becoming null, which
-- is what we want here. Because this model is a view, the error appears when
-- something READS the column (a test, or a table built on top), not when
-- the view is created.

with source as (

    select * from {{ source('bronze', 'orders') }}

),

renamed as (

    select
        -- keys
        order_id,
        customer_id,

        -- attributes
        order_status,

        -- the life of an order, in the order it happens
        cast(order_purchase_timestamp as timestamp_ntz) as purchased_at,
        cast(order_approved_at as timestamp_ntz) as approved_at,
        cast(order_delivered_carrier_date as timestamp_ntz) as delivered_to_carrier_at,
        cast(order_delivered_customer_date as timestamp_ntz) as delivered_to_customer_at,

        -- always midnight in the source, so it is a date, not a moment
        cast(order_estimated_delivery_date as date) as estimated_delivery_date,

        -- load metadata: _ingested_at drives the incremental model (Phase 5b);
        -- _source_file names the monthly slice this order was landed in
        _ingested_at,
        _source_file

    from source

)

select * from renamed
