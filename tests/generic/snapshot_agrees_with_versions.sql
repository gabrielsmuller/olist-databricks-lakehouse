{#
    A generic test that puts the two ways of keeping history side by side:
    a dbt SNAPSHOT (what dbt happened to observe, run after run) and the
    versions DERIVED FROM BRONZE (every row bronze ever received). Whatever
    the snapshot has captured must agree with bronze.

    The snapshots here use the timestamp strategy on _ingested_at, so a
    snapshot row's dbt_valid_from IS the _ingested_at of the bronze row it
    recorded. That gives an exact way to pair the two: (id, dbt_valid_from)
    in the snapshot = (id, _ingested_at) in the versions model.

    A snapshot row is returned (= a failure) when

      * no bronze-derived version has that id and load time: the snapshot
        holds a version bronze never had;
      * the paired version's attributes differ from what the snapshot
        recorded (compared with macros/all_columns_equal.sql, which
        treats two nulls as equal);
      * the snapshot thinks the row is current (dbt_valid_to is null) but a
        newer version of the id exists in bronze; this fails when the
        snapshot has not been run since a change batch landed;
      * the snapshot closed the row (dbt_valid_to is set) at a moment that
        is not the load time of a later bronze version of the same id.

    What it deliberately does NOT assert: that the snapshot has EVERY
    version. A snapshot only sees the state at the moments it runs. A
    version that came and went between two runs, or that existed before the
    first run, is simply not in it. That is the reason the dimensions are
    built from bronze and not from the snapshot, and the test must pass in a
    brand-new schema where the snapshot has one row per id.

    Arguments
      column_name   the id column (dbt fills this in)
      versions      the bronze-derived versions model, as ref('...')
      attributes    the columns whose values must be equal on both sides
#}
{% test snapshot_agrees_with_versions(model, column_name, versions, attributes) %}

with snapshot_rows as (

    select * from {{ model }}

),

versions as (

    select * from {{ versions }}

),

newest_version as (

    select
        {{ column_name }} as id,
        max(_ingested_at) as newest_ingested_at
    from versions
    group by {{ column_name }}

),

compared as (

    select
        snapshot_rows.{{ column_name }} as id,
        snapshot_rows.dbt_valid_from,
        snapshot_rows.dbt_valid_to,
        versions.{{ column_name }} is null as is_missing_from_bronze,
        not {{ all_columns_equal('snapshot_rows', 'versions', attributes) }}
            as has_different_attributes,
        snapshot_rows.dbt_valid_to is null
        and snapshot_rows.dbt_valid_from != newest_version.newest_ingested_at
            as is_stale,
        snapshot_rows.dbt_valid_to is not null
        and not exists (
            select 1
            from versions as later_versions
            where
                later_versions.{{ column_name }} = snapshot_rows.{{ column_name }}
                and later_versions._ingested_at = snapshot_rows.dbt_valid_to
                and later_versions._ingested_at > snapshot_rows.dbt_valid_from
        ) as has_unexplained_end
    from snapshot_rows
    left join versions
        on
            snapshot_rows.{{ column_name }} = versions.{{ column_name }}
            and snapshot_rows.dbt_valid_from = versions._ingested_at
    left join newest_version
        on snapshot_rows.{{ column_name }} = newest_version.id

)

select *
from compared
where
    is_missing_from_bronze
    or has_different_attributes
    or is_stale
    or has_unexplained_end

{% endtest %}
