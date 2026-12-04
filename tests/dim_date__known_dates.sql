-- A singular test: a few calendar days whose attributes were worked out by
-- hand, compared with what dim_date holds. It returns the days that are
-- missing from dim_date or differ in any attribute; no rows means it passed.
--
-- Why it exists: the not_null tests prove every attribute is FILLED, not
-- that it is RIGHT. A week number off by one, or a week starting on Sunday,
-- is filled in and wrong. This pins the values down for the days where
-- calendars usually go wrong:
--
--   2016-01-01  a Friday that belongs to ISO week 53 of 2015
--   2017-01-01  a Sunday (weekend, last day of ISO week 52 of 2016)
--   2018-05-17  an ordinary Thursday in the middle of a quarter
--   2020-12-31  the last day of the calendar, day 366 of a leap year, in a
--               year that has 53 ISO weeks
--
-- <=> is null-safe equality, so a null attribute counts as a difference
-- (with = the comparison would be null and the row would not be reported).

with expected as (

    select
        cast(date_day as date) as date_day,
        year_number,
        quarter_number,
        month_number,
        month_label,
        quarter_label,
        cast(month_start_date as date) as month_start_date,
        cast(quarter_start_date as date) as quarter_start_date,
        iso_year_number,
        iso_week_number,
        cast(week_start_date as date) as week_start_date,
        day_of_year,
        day_of_week_number,
        day_name,
        is_weekend
    from
        values
        (
            '2016-01-01', 2016, 1, 1, '2016-01', '2016-Q1', '2016-01-01', '2016-01-01',
            2015, 53, '2015-12-28', 1, 5, 'Friday', false
        ),
        (
            '2017-01-01', 2017, 1, 1, '2017-01', '2017-Q1', '2017-01-01', '2017-01-01',
            2016, 52, '2016-12-26', 1, 7, 'Sunday', true
        ),
        (
            '2018-05-17', 2018, 2, 5, '2018-05', '2018-Q2', '2018-05-01', '2018-04-01',
            2018, 20, '2018-05-14', 137, 4, 'Thursday', false
        ),
        (
            '2020-12-31', 2020, 4, 12, '2020-12', '2020-Q4', '2020-12-01', '2020-10-01',
            2020, 53, '2020-12-28', 366, 4, 'Thursday', false
        )
            as known_days (
                date_day, year_number, quarter_number, month_number, month_label, quarter_label,
                month_start_date, quarter_start_date, iso_year_number, iso_week_number,
                week_start_date, day_of_year, day_of_week_number, day_name, is_weekend
            )

),

actual as (

    select * from {{ ref('dim_date') }}

)

select
    expected.date_day,
    actual.date_day is null as is_missing_from_dim_date
from expected
left join actual
    on expected.date_day = actual.date_day
where
    not (
        actual.year_number <=> expected.year_number
        and actual.quarter_number <=> expected.quarter_number
        and actual.month_number <=> expected.month_number
        and actual.month_label <=> expected.month_label
        and actual.quarter_label <=> expected.quarter_label
        and actual.month_start_date <=> expected.month_start_date
        and actual.quarter_start_date <=> expected.quarter_start_date
        and actual.iso_year_number <=> expected.iso_year_number
        and actual.iso_week_number <=> expected.iso_week_number
        and actual.week_start_date <=> expected.week_start_date
        and actual.day_of_year <=> expected.day_of_year
        and actual.day_of_week_number <=> expected.day_of_week_number
        and actual.day_name <=> expected.day_name
        and actual.is_weekend <=> expected.is_weekend
    )
