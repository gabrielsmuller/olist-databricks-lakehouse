{#
    A generic test for models that keep "the current row per id" out of an
    append-only table: the row kept must be the NEWEST one.

    Why unique + not_null are not enough: they prove there is one row per id,
    not that it is the right one. If the sort in the model were flipped
    (asc instead of desc) the model would keep the OLDEST version of every
    seller, still one row per id, and both tests would pass. This test fails
    in that case.

    It compares, for every id in the history table, the newest _ingested_at
    there with the _ingested_at of the row the model kept. A row comes back
    (= a failure) when they differ, and also when an id from the history is
    missing from the model altogether.

    Arguments
      column_name   the id column (dbt fills this in when the test is listed
                    under a column)
      history       the append-only table, written as source('...', '...')
#}
{% test is_latest_version_of(model, column_name, history) %}

with newest_in_history as (

    select
        {{ column_name }} as id,
        max(_ingested_at) as newest_ingested_at
    from {{ history }}
    group by {{ column_name }}

),

kept as (

    select
        {{ column_name }} as id,
        _ingested_at as kept_ingested_at
    from {{ model }}

)

select
    newest_in_history.id,
    newest_in_history.newest_ingested_at,
    kept.kept_ingested_at
from newest_in_history
left join kept
    on newest_in_history.id = kept.id
where
    kept.id is null
    or kept.kept_ingested_at != newest_in_history.newest_ingested_at

{% endtest %}
