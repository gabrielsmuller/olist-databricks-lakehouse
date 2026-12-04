-- One row per VERSION of a seller, plus one "unknown" row. Grain: seller_key.
--
-- A dimension describes the things a fact row is about: who sold it, what
-- was sold, to whom, when. Its columns are what reports group and filter by.
--
-- TYPE 2: HISTORY IS KEPT. A seller who moves is not overwritten. The old
-- address stays as one row, the new address is added as another, and three
-- columns say when each applied:
--
--   valid_from   first day the version is valid (included)
--   valid_to     day the next version takes over (NOT included);
--                9999-12-31 on the current version, meaning "not ended"
--   is_current   true on the version in force now: exactly one per seller
--
-- A sale is linked to the version valid on its purchase date, so "sales by
-- seller state" reports each sale in the state the seller was in when it
-- was made. (The alternative, "type 1", keeps one row per seller and
-- overwrites it: simpler, but every past sale moves with the seller.) How
-- the dates are derived is in int_sellers__versioned.
--
-- For the CURRENT address of every seller, whatever the date of the sale,
-- filter on is_current; docs/GOLD.md shows the query.
--
-- THE KEY. seller_id is the NATURAL key: the id the source system gave the
-- seller. It repeats here, once per version, so it cannot identify a row.
-- seller_key is a SURROGATE key: one this project makes up, an md5 hash of
-- (seller_id, valid_from) produced by dbt_utils.generate_surrogate_key, one
-- per version. The fact table stores seller_key, so a fact row points at one
-- precise version and a query joins on plain equality, with no date logic.
--
-- Why a hash and not 1, 2, 3...: a hash is computed from the row itself, so
-- it is the same on every run and in every environment (dev, CI, prod), and
-- models can be rebuilt in any order. A sequence depends on the order rows
-- happen to be inserted in. valid_from is a date for the same reason: the
-- hash is taken over its text, and a date's text is the same in every
-- session, which a timestamp's is not.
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
-- the zip prefix, never on the city name, and it is a left join: a few
-- sellers' prefixes are not in the lookup, and they keep what they typed.
-- Each version is looked up by ITS OWN zip prefix.

with seller_versions as (

    select * from {{ ref('int_sellers__versioned') }}

),

geolocation as (

    select * from {{ ref('int_geolocation__collapsed_to_zip_prefix') }}

),

-- geolocation has exactly one row per zip prefix, so this cannot multiply
joined as (

    select
        {{ dbt_utils.generate_surrogate_key([
            'seller_versions.seller_id',
            'seller_versions.valid_from'
        ]) }} as seller_key,
        seller_versions.seller_id,

        seller_versions.valid_from,
        seller_versions.valid_to,
        seller_versions.is_current,

        seller_versions.seller_zip_code_prefix,
        coalesce(geolocation.geolocation_city, seller_versions.seller_city) as seller_city,
        coalesce(geolocation.geolocation_state, seller_versions.seller_state) as seller_state,
        seller_versions.seller_city as seller_city_as_given,
        seller_versions.seller_state as seller_state_as_given,

        -- false when the zip prefix is not in the lookup: city and state are
        -- then the typed ones and there is no position
        geolocation.geolocation_zip_code_prefix is not null as has_geolocation,
        geolocation.latitude,
        geolocation.longitude,

        -- load metadata of THIS version: when its row reached bronze, and
        -- from which file. Not a business date; valid_from is.
        seller_versions._ingested_at,
        seller_versions._source_file

    from seller_versions
    left join geolocation
        on seller_versions.seller_zip_code_prefix = geolocation.geolocation_zip_code_prefix

),

-- The unknown member (see macros/unknown_key.sql). It is valid over all of
-- time and current, so it obeys the same rules as every other seller: one
-- current row, a range with no gap. The casts give the nulls the same types
-- as the columns above, which a union requires.
unknown_member as (

    select
        {{ unknown_key() }} as seller_key,
        'unknown' as seller_id,
        {{ scd2_first_valid_from() }} as valid_from,
        {{ scd2_open_valid_to() }} as valid_to,
        true as is_current,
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
