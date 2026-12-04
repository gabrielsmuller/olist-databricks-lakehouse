-- One row per raw geolocation point. This model has NO key.
--
-- TRAP: the source is a list of about a million points, not a lookup. A zip
-- prefix has up to 1,146 rows, and a quarter of all rows are exact copies of
-- another row.
--
-- Those copies are deliberately NOT removed here. A row is one observation of
-- "an address in this prefix is at this point", and a busy street is observed
-- many times. Removing repeats would change the weight of each point when the
-- prefix is collapsed to a single position. The collapse to one row per
-- prefix is int_geolocation__collapsed_to_zip_prefix; join to that model,
-- never to this one.

with source as (

    select * from {{ source('bronze', 'geolocation') }}

),

renamed as (

    select
        -- text, never a number: a zip prefix can start with 0
        geolocation_zip_code_prefix,

        cast(geolocation_lat as double) as latitude,
        cast(geolocation_lng as double) as longitude,

        -- 'são paulo', 'sao paulo' and 'sao  paulo' all become 'sao paulo'
        {{ strip_accents(clean_text('geolocation_city')) }} as geolocation_city,
        upper(trim(geolocation_state)) as geolocation_state,

        _ingested_at

    from source

)

select * from renamed
