-- One row per zip code prefix. Grain: geolocation_zip_code_prefix.
--
-- Turns a million raw points into a lookup that is safe to join: one position
-- and one city/state per prefix. Three rules, each with a reason:
--
-- 1. Position = the MEDIAN latitude and the MEDIAN longitude of the prefix's
--    points. Not the average: some points are plainly wrong (a Brazilian zip
--    located in Portugal), and one such point drags an average far out to
--    sea, while a median ignores it as long as most points are right.
--
-- 2. Points outside Brazil are ignored for the position. The box below is
--    Brazil's extent including its Atlantic islands (Fernando de Noronha at
--    longitude -32.4 is real and stays in). This matters for prefixes with
--    only one or two points, where a median cannot outvote a bad point. A
--    prefix whose every point is outside the box keeps its row, with a null
--    position: an honest "unknown" is better than a pin in Europe.
--
-- 3. City and state = the most frequent (city, state) pair among the
--    prefix's points, chosen as a pair so that they always belong together.
--    Ties (174 prefixes) go to the alphabetically first pair, only so that
--    the answer is the same on every run.
--
-- Materialized as a table (unlike the other intermediate models): the data
-- is static and this query scans a million rows, so as a view it would redo
-- that work for every query and every test that touches it.

{{ config(materialized='table') }}

with points as (

    select * from {{ ref('stg_olist__geolocation') }}

),

positions as (

    select
        geolocation_zip_code_prefix,
        count(*) as point_count,
        median(
            case
                when
                    latitude between -34.0 and 5.5
                    and longitude between -74.1 and -28.6
                    then latitude
            end
        ) as latitude,
        median(
            case
                when
                    latitude between -34.0 and 5.5
                    and longitude between -74.1 and -28.6
                    then longitude
            end
        ) as longitude
    from points
    group by geolocation_zip_code_prefix

),

city_state_counts as (

    select
        geolocation_zip_code_prefix,
        geolocation_city,
        geolocation_state,
        count(*) as point_count
    from points
    group by geolocation_zip_code_prefix, geolocation_city, geolocation_state

),

top_city_state as (

    select
        geolocation_zip_code_prefix,
        geolocation_city,
        geolocation_state
    from city_state_counts
    qualify row_number() over (
        partition by geolocation_zip_code_prefix
        order by point_count desc, geolocation_city asc, geolocation_state asc
    ) = 1

),

joined as (

    select
        positions.geolocation_zip_code_prefix,
        top_city_state.geolocation_city,
        top_city_state.geolocation_state,
        positions.latitude,
        positions.longitude,
        positions.point_count
    from positions
    inner join top_city_state
        on positions.geolocation_zip_code_prefix = top_city_state.geolocation_zip_code_prefix

)

select * from joined
