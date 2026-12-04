-- One row per seller, plus one "unknown" row. Grain: seller_key.
--
-- A dimension describes the things a fact row is about: who sold it, what
-- was sold, to whom, when. Its columns are what reports group and filter by.
--
-- THE KEY. seller_id is the NATURAL key: the id the source system gave the
-- seller. seller_key is a SURROGATE key: one this project makes up, an md5
-- hash produced by dbt_utils.generate_surrogate_key. The fact table joins on
-- the surrogate.
--
-- Why bother, when seller_id is already unique here? Because of Phase 5.
-- Today this is a "type 1" dimension: one row per seller, showing the current
-- address, and a seller who moves is simply overwritten. Phase 5 will keep
-- history instead ("type 2"): a seller who moves gets a second row with its
-- own validity dates. seller_id then repeats, so it can no longer be the key;
-- the key becomes a hash of (seller_id, valid_from), one per VERSION. The
-- fact's seller_key column keeps its name, type and meaning ("the row of
-- dim_seller that describes this sale's seller"), and only the join that
-- fills it changes. Had the fact joined on seller_id, every query and
-- dashboard on top would have to change with it.
--
-- Why a hash and not 1, 2, 3...: a hash is computed from the row itself, so
-- it is the same on every run and in every environment (dev, CI, prod), and
-- models can be rebuilt in any order. A sequence depends on the order rows
-- happen to be inserted in.
--
-- CITY AND STATE. The source values are free text typed by the seller, and
-- they are wrong for a few: 35 sellers give a state that is not the state of
-- their own zip code (most say SP), and about 100 spell their city in a way
-- that matches nothing else. So this model looks the zip prefix up in the
-- geolocation table and reports THAT city and state:
--
--   seller_city, seller_state                    for reporting: from the zip
--                                                prefix when it is in the
--                                                lookup, else as typed
--   seller_city_as_given, seller_state_as_given  exactly as in silver
--
-- "Sales by seller state" should therefore use seller_state. The join is on
-- the zip prefix, never on the city name, and it is a left join: 7 sellers'
-- prefixes are not in the lookup, and they keep what they typed.

with sellers as (

    select * from {{ ref('stg_olist__sellers') }}

),

geolocation as (

    select * from {{ ref('int_geolocation__collapsed_to_zip_prefix') }}

),

-- geolocation has exactly one row per zip prefix, so this cannot multiply
joined as (

    select
        {{ dbt_utils.generate_surrogate_key(['sellers.seller_id']) }} as seller_key,
        sellers.seller_id,

        sellers.seller_zip_code_prefix,
        coalesce(geolocation.geolocation_city, sellers.seller_city) as seller_city,
        coalesce(geolocation.geolocation_state, sellers.seller_state) as seller_state,
        sellers.seller_city as seller_city_as_given,
        sellers.seller_state as seller_state_as_given,

        -- false when the zip prefix is not in the lookup: city and state are
        -- then the typed ones and there is no position
        geolocation.geolocation_zip_code_prefix is not null as has_geolocation,
        geolocation.latitude,
        geolocation.longitude,

        -- load metadata of the seller's current version. _ingested_at moves
        -- when a new version lands, so it works as "updated at".
        sellers._ingested_at,
        sellers._source_file

    from sellers
    left join geolocation
        on sellers.seller_zip_code_prefix = geolocation.geolocation_zip_code_prefix

),

-- The unknown member (see macros/unknown_key.sql). The casts give the nulls
-- the same types as the columns above, which a union requires.
unknown_member as (

    select
        {{ unknown_key() }} as seller_key,
        'unknown' as seller_id,
        cast(null as string) as seller_zip_code_prefix,
        'unknown' as seller_city,
        'unknown' as seller_state,
        cast(null as string) as seller_city_as_given,
        cast(null as string) as seller_state_as_given,
        false as has_geolocation,
        cast(null as double) as latitude,
        cast(null as double) as longitude,
        cast(null as timestamp) as _ingested_at,
        cast(null as string) as _source_file

),

unioned as (

    select * from joined
    union all
    select * from unknown_member

)

select * from unioned
