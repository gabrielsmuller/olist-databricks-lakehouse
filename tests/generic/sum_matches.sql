{#
    A generic test that guards an aggregation: the total of a column in the
    model under test must equal the total of an expression in the model it
    was built from.

    Why it is needed: unique + not_null on the key prove that an aggregate
    has the right GRAIN, but not that it kept the right AMOUNTS. A join that
    fans out before the group by, or a filter that drops rows, still produces
    one row per order; only the totals give it away. This compares them.

    Arguments
      column_name     the column of the tested model to sum (dbt fills this
                      in when the test is listed under a column)
      to              the parent model, written as ref('...')
      to_expression   what to sum in the parent. A column name, or "1" to
                      count rows (so sum(payment_count) = number of payments).

    Amounts are decimals, so the comparison is exact: no rounding tolerance.
    The test returns one row when the totals differ and none when they agree.
#}
{% test sum_matches(model, column_name, to, to_expression) %}

with child as (

    select coalesce(sum({{ column_name }}), 0) as total
    from {{ model }}

),

parent as (

    select coalesce(sum({{ to_expression }}), 0) as total
    from {{ to }}

)

select
    child.total as total_in_model,
    parent.total as total_in_parent
from child
cross join parent
where child.total != parent.total

{% endtest %}
