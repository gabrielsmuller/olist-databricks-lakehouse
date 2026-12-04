-- One row per calendar day. Grain: date_day.
--
-- A date dimension exists so that every report groups time the same way.
-- Without it, each query writes its own date_format() or trunc(), and two
-- dashboards end up disagreeing on what "week 1" is. With it, a query joins
-- the fact's date to date_day and groups by a ready-made column.
--
-- It is GENERATED, not read from a source: sequence() makes an array holding
-- every day between two dates and explode() turns that array into rows. A
-- calendar built this way has no gaps, which a list of "dates that happen to
-- appear in orders" would have (no order was placed in November 2016, and a
-- chart by month should still show that month, empty).
--
-- The range is fixed on purpose: whole years, 2016 to 2020. The data runs
-- from 2016-09-04 (first purchase) to late 2018 (last deliveries and
-- estimates), so this covers it with a margin. Deriving the range from the
-- data instead would make the calendar change shape with every load. If a
-- date ever falls outside the range, the relationships tests on the fact
-- fail, which is the signal to widen it here.
--
-- The key is the date itself. The other dimensions get a hashed surrogate key
-- because their natural keys can gain versions (see dim_seller); a calendar
-- day cannot, it is already compact, and a date key can be filtered without
-- joining at all (where purchase_date >= '2018-01-01').
--
-- The fact refers to this table several times, once per ROLE: purchase_date,
-- delivered_date and estimated_delivery_date all point at date_day. This is
-- called a role-playing dimension: one table, joined under a different alias
-- for each role.

with days as (

    select explode(sequence(date '2016-01-01', date '2020-12-31', interval 1 day)) as date_day

),

calendar as (

    select
        date_day,

        year(date_day) as year_number,
        quarter(date_day) as quarter_number,
        month(date_day) as month_number,
        date_format(date_day, 'MMMM') as month_name,

        -- '2018-05': sorts correctly as text, handy as a chart label
        date_format(date_day, 'yyyy-MM') as month_label,
        concat(year(date_day), '-Q', quarter(date_day)) as quarter_label,

        -- first day of the month / quarter / year: a real date, so a chart
        -- axis treats it as time and not as a category
        --
        -- The unit must be spelled 'QUARTER'. trunc() does not fail on a unit
        -- it does not know: it returns null. 'Q' is not a unit on Databricks,
        -- and an earlier version of this model that used it produced a column
        -- of nulls that the contract let through, because a contract checks a
        -- column's type and not its values. The not_null tests and the
        -- known-dates test on this model are there for that reason.
        cast(trunc(date_day, 'MM') as date) as month_start_date,
        cast(trunc(date_day, 'QUARTER') as date) as quarter_start_date,
        cast(trunc(date_day, 'YEAR') as date) as year_start_date,

        -- ISO week: weeks start on Monday, and week 1 is the week holding the
        -- year's first Thursday. So a week can straddle two calendar years,
        -- and it belongs as a whole to ONE ISO year: 2017-01-01 (a Sunday) is
        -- in week 52 of ISO year 2016.
        --
        -- That is why iso_year_number exists. Grouping by year_number and
        -- iso_week_number would put 2017-01-01 in "2017, week 52", next to
        -- the last days of December 2017. ALWAYS group iso_week_number
        -- together with iso_year_number, or simply group by week_start_date
        -- (the Monday of the week), which is unambiguous and sorts as time.
        cast(extract(yearofweek from date_day) as int) as iso_year_number,
        weekofyear(date_day) as iso_week_number,
        cast(trunc(date_day, 'WEEK') as date) as week_start_date,

        dayofmonth(date_day) as day_of_month,
        dayofyear(date_day) as day_of_year,

        -- weekday() counts from 0 = Monday; +1 gives the ISO numbering,
        -- 1 = Monday to 7 = Sunday
        weekday(date_day) + 1 as day_of_week_number,
        date_format(date_day, 'EEEE') as day_name,
        weekday(date_day) >= 5 as is_weekend

    from days

)

select * from calendar
