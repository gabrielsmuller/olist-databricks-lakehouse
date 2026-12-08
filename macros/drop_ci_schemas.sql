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
      * it only accepts a prefix it recognises as throwaway: `ci` or
        `verify`, optionally followed by _parts of lower-case letters and
        digits (ci_pr42, ci_manual, verify, verify_2). Everything else is
        refused, in case DBT_CI_SCHEMA is ever set to something else by
        mistake. This is an ALLOW list on purpose. A list of forbidden
        names (dev, prod, ...) would let through every name nobody thought
        of. The prefix is lower-cased first, because Unity Catalog treats
        schema names without regard to case: DEV_silver is dev_silver.

    Bronze is never touched: it is not one of the three names.

    To see what a prefix would do without dropping anything:

        dbt run-operation drop_ci_schemas --target ci --args '{dry_run: true}'

    It applies the same two checks and then only prints the schema names.
#}
{% macro drop_ci_schemas(dry_run=false) %}

    {% if target.name != 'ci' %}
        {{ exceptions.raise_compiler_error(
            "drop_ci_schemas only runs on the ci target (this is '" ~ target.name ~ "')."
        ) }}
    {% endif %}

    {% set prefix = target.schema | trim | lower %}
    {% if not modules.re.fullmatch('(ci|verify)(_[a-z0-9]+)*', prefix) %}
        {{ exceptions.raise_compiler_error(
            "Refusing to drop schemas with the prefix '" ~ prefix
            ~ "': it must be ci or verify, optionally followed by _parts of letters and digits."
        ) }}
    {% endif %}

    {% for layer in ['silver', 'gold', 'snapshots'] %}
        {% set schema_name = prefix ~ '_' ~ layer %}
        {% if dry_run %}
            {{ log("would drop " ~ schema_name ~ " (dry run: nothing sent to the warehouse)", info=true) }}
        {% else %}
            {% do run_query("drop schema if exists " ~ target.database ~ "." ~ schema_name ~ " cascade") %}
            {{ log("dropped " ~ schema_name ~ " (if it existed)", info=true) }}
        {% endif %}
    {% endfor %}

{% endmacro %}
