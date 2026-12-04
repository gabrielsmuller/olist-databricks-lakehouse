{#
    drop_ci_schemas: remove the schemas a throwaway `ci` build created.

        dbt run-operation drop_ci_schemas --target ci

    The `ci` target builds into schemas prefixed with DBT_CI_SCHEMA
    (macros/generate_schema_name.sql): ci_pr42_silver, ci_pr42_gold,
    ci_pr42_snapshots. Nothing removes them afterwards, so each pull request
    (and each run of scripts/verify-incremental.ps1) would leave three
    schemas behind. This drops exactly those three.

    It is destructive, so it is fenced in twice:

      * it refuses to run on any target but `ci`. dev and prod schemas hold
        things that cannot be rebuilt from bronze (the snapshot tables);
      * it refuses a prefix that is empty or is one of the names the other
        targets use, in case DBT_CI_SCHEMA is ever set to one by mistake.

    Bronze is never touched: it is not one of the three names.
#}
{% macro drop_ci_schemas() %}

    {% if target.name != 'ci' %}
        {{ exceptions.raise_compiler_error(
            "drop_ci_schemas only runs on the ci target (this is '" ~ target.name ~ "')."
        ) }}
    {% endif %}

    {% set prefix = target.schema | trim %}
    {% if prefix in ['', 'dev', 'prod', 'default', 'bronze', 'silver', 'gold', 'snapshots'] %}
        {{ exceptions.raise_compiler_error(
            "Refusing to drop schemas with the prefix '" ~ prefix ~ "'."
        ) }}
    {% endif %}

    {% for layer in ['silver', 'gold', 'snapshots'] %}
        {% set schema_name = prefix ~ '_' ~ layer %}
        {% do run_query("drop schema if exists " ~ target.database ~ "." ~ schema_name ~ " cascade") %}
        {{ log("dropped " ~ schema_name ~ " (if it existed)", info=true) }}
    {% endfor %}

{% endmacro %}
