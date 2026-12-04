{#
    all_columns_equal: one condition that is true when two rows hold the
    same value in every listed column.

        {{ all_columns_equal('a', 'b', ['city', 'state']) }}

    becomes

        (a.city <=> b.city and a.state <=> b.state)

    <=> is NULL-SAFE equality. Plain = answers null when either side is
    null, so two rows that both lack a city would count as "not equal";
    <=> says two nulls are equal and a null and a value are different,
    which is what "the same" means when comparing two copies of a row.

    Used by tests/generic/snapshot_agrees_with_versions.sql. With an empty
    list it renders (true): nothing to compare, nothing differs.
#}
{% macro all_columns_equal(left_alias, right_alias, columns) -%}
    {%- set comparisons = [] -%}
    {%- for column in columns -%}
        {%- do comparisons.append(left_alias ~ '.' ~ column ~ ' <=> ' ~ right_alias ~ '.' ~ column) -%}
    {%- endfor -%}
    ({{ comparisons | join(' and ') if comparisons else 'true' }})
{%- endmacro %}
