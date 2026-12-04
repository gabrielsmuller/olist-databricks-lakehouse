{#
    unknown_key: the surrogate key of the "unknown" member that every
    dimension except dim_date carries.

    What an unknown member is: one extra row in a dimension that stands for
    "we do not know which customer / product / seller this is". A fact row
    whose natural key finds no match in the dimension points at that row
    instead of holding a null key or being dropped by an inner join. The sale
    stays in every total and shows up in reports under 'unknown', where
    somebody will notice it.

    Why '-1' and not a hash: real keys are 32-character md5 hashes, so '-1'
    can never collide with one and is easy to spot and to filter on.

    Why a macro for one literal: the value is written in four models (three
    dimensions and the fact). If it were typed by hand in each, changing it in
    one place would silently disconnect the fact from the unknown rows.
#}
{% macro unknown_key() -%}
    '-1'
{%- endmacro %}
