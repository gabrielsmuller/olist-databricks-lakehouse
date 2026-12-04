{#
    A generic test for a type 2 (SCD2) model: for every natural id, the
    versions cover all of time, and exactly one of them is current.

    It is listed under the natural id column (seller_id, product_id) and
    checks, per id:

      * the earliest valid_from is scd2_first_valid_from(): the history
        starts at the beginning, so even the oldest sale finds a version;
      * the latest valid_to is scd2_open_valid_to(): the history has not
        ended, so the newest sale finds one too;
      * exactly one row has is_current = true;
      * the current row is the one whose range is open-ended, and no other.

    What it does NOT check is the middle: that each version ends exactly
    where the next begins. dbt_utils.mutually_exclusive_ranges does that
    (no overlap, no gap) and is listed next to this test. Together they say:
    any date falls in exactly one version of every id. That is the property
    the fact table's join relies on.

    Why unique + not_null on the key are not enough: they would pass on a
    seller with two "current" versions, or with a hole between two versions
    into which sales silently fall (and land on the unknown member).

    Arguments
      column_name   the natural id (dbt fills this in)
      valid_from, valid_to, is_current
                    the three validity columns, under their default names

    Returns one row per id that breaks any of the rules.
#}
{% test validity_covers_all_time(
    model, column_name, valid_from='valid_from', valid_to='valid_to', is_current='is_current'
) %}

with per_id as (

    select
        {{ column_name }} as id,
        min({{ valid_from }}) as first_valid_from,
        max({{ valid_to }}) as last_valid_to,
        count_if({{ is_current }}) as current_rows,
        count_if({{ valid_to }} = {{ scd2_open_valid_to() }}) as open_ended_rows,
        count_if({{ is_current }} and {{ valid_to }} = {{ scd2_open_valid_to() }})
            as current_and_open_ended_rows
    from {{ model }}
    group by {{ column_name }}

)

select *
from per_id
where
    first_valid_from != {{ scd2_first_valid_from() }}
    or last_valid_to != {{ scd2_open_valid_to() }}
    or current_rows != 1
    or open_ended_rows != 1
    or current_and_open_ended_rows != 1

{% endtest %}
