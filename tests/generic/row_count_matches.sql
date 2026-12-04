{#
    A generic test: the model has exactly as many rows as another model, plus
    a stated number of rows it adds itself.

    Why not dbt_utils.equal_rowcount: the dimensions add one "unknown" member
    to the rows they read, so they are meant to be exactly ONE row longer than
    their parent. This test lets the .yml say so (added_rows: 1) instead of
    giving up the check.

    What it guards: a join inside the model that multiplies rows, or a filter
    or inner join that drops them. A unique key cannot see dropped rows; a row
    count can.

    Arguments
      to           the model to compare with, written as ref('...')
      added_rows   rows this model has on top of the other one (default 0)

    Returns one row when the counts differ and none when they agree.
#}
{% test row_count_matches(model, to, added_rows=0) %}

with this_model as (

    select count(*) as row_count
    from {{ model }}

),

other_model as (

    select count(*) as row_count
    from {{ to }}

)

select
    this_model.row_count as rows_in_model,
    other_model.row_count as rows_in_other,
    {{ added_rows }} as rows_expected_on_top
from this_model
cross join other_model
where this_model.row_count != other_model.row_count + {{ added_rows }}

{% endtest %}
