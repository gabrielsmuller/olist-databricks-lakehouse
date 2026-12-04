{#
    assert_same_rows: prove that two tables hold exactly the same rows.

    Used by scripts/verify-incremental.ps1 to answer the one question an
    incremental model must be able to answer: "is the table I have been
    adding to, run after run, the same table a rebuild from scratch would
    give?" It is an OPERATION, not a model or a test: run it with

        dbt run-operation assert_same_rows --args "{a: dev_gold.fct_order_items, b: verify_gold.fct_order_items, key: order_item_key}"

    `dbt run-operation` runs a macro on its own, outside the DAG. That fits
    here because the comparison needs a second copy of the table, built by
    another target, which a test inside one `dbt build` cannot ask for.

    How it compares:

      * ROW COUNT of each table.
      * A CHECKSUM PER ROW: every column of the row is packed into one JSON
        text and hashed (sha2). The JSON carries the column names, so a null
        cannot hide: (1, null) and (null, 1) give different texts. Hashing
        the columns one after another without their names would let those
        two collide.
      * The two tables are FULL OUTER JOINED on the key, which sorts every
        key into one of four groups: only in a, only in b, in both with the
        same checksum, in both with a different checksum.

    It fails (non-zero exit code) unless the counts are equal and the three
    "bad" groups are empty. Up to ten offending keys are printed.

    Arguments
      a, b   the two tables, as "schema.table" in the target's catalog
      key    the column that identifies a row in both
#}
{% macro assert_same_rows(a, b, key) %}

    {% set relation_a = api.Relation.create(
        database=target.database, schema=a.split('.')[0], identifier=a.split('.')[1]
    ) %}
    {% set relation_b = api.Relation.create(
        database=target.database, schema=b.split('.')[0], identifier=b.split('.')[1]
    ) %}

    {# Compare on the columns of a. If b lacks one, the query fails, which is
       the right answer to "are they the same table". #}
    {% set columns = adapter.get_columns_in_relation(relation_a) | map(attribute='name') | list %}
    {% if columns | length == 0 %}
        {{ exceptions.raise_compiler_error(a ~ " does not exist or has no columns.") }}
    {% endif %}

    {% set hashed %}
        with hashed_a as (
            select
                {{ key }} as row_key,
                sha2(to_json(struct({{ columns | join(', ') }})), 256) as row_hash
            from {{ relation_a }}
        ),

        hashed_b as (
            select
                {{ key }} as row_key,
                sha2(to_json(struct({{ columns | join(', ') }})), 256) as row_hash
            from {{ relation_b }}
        ),

        compared as (
            select
                coalesce(hashed_a.row_key, hashed_b.row_key) as row_key,
                case
                    when hashed_b.row_key is null then 'only in a'
                    when hashed_a.row_key is null then 'only in b'
                    when hashed_a.row_hash != hashed_b.row_hash then 'different'
                    else 'same'
                end as verdict
            from hashed_a
            full outer join hashed_b
                on hashed_a.row_key = hashed_b.row_key
        )
    {% endset %}

    {% set summary = run_query(hashed ~ "
        select
            (select count(*) from hashed_a) as rows_a,
            (select count(*) from hashed_b) as rows_b,
            count_if(verdict = 'same') as same,
            count_if(verdict = 'different') as different,
            count_if(verdict = 'only in a') as only_in_a,
            count_if(verdict = 'only in b') as only_in_b
        from compared
    ").rows[0] %}

    {{ log("a = " ~ a ~ ", b = " ~ b ~ ", key = " ~ key ~ ", " ~ columns | length ~ " columns", info=true) }}
    {{ log("rows in a .............. " ~ summary['rows_a'], info=true) }}
    {{ log("rows in b .............. " ~ summary['rows_b'], info=true) }}
    {{ log("same key, same checksum  " ~ summary['same'], info=true) }}
    {{ log("same key, different .... " ~ summary['different'], info=true) }}
    {{ log("only in a .............. " ~ summary['only_in_a'], info=true) }}
    {{ log("only in b .............. " ~ summary['only_in_b'], info=true) }}

    {% set bad = summary['different'] + summary['only_in_a'] + summary['only_in_b'] %}
    {% if bad > 0 or summary['rows_a'] != summary['rows_b'] %}
        {% set examples = run_query(hashed ~ "
            select row_key, verdict from compared where verdict != 'same' order by row_key limit 10
        ") %}
        {% for row in examples.rows %}
            {{ log("  " ~ row['verdict'] ~ ": " ~ row['row_key'], info=true) }}
        {% endfor %}
        {{ exceptions.raise_compiler_error("NOT EQUAL: " ~ a ~ " and " ~ b ~ " differ.") }}
    {% endif %}

    {{ log("EQUAL: the two tables hold the same " ~ summary['rows_a'] ~ " rows.", info=true) }}

{% endmacro %}
