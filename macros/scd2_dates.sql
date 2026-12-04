{#
    The two fixed dates that bound a type 2 (SCD2) dimension's validity
    ranges. See "History: type 2 dimensions" in docs/GOLD.md.

    Every version of a seller or product is valid over a range

        valid_from <= date < valid_to        (a HALF-OPEN range)

    The first version of an id starts at scd2_first_valid_from(), the
    current version ends at scd2_open_valid_to(), and each version in
    between ends exactly where the next begins. So the versions of an id
    cover every date exactly once, and a sale always finds one version.

    Why they are macros: each value is written in several models and tests.
    Typed by hand, a change in one place would open a gap between the
    dimension and the join that reads it.
#}

{#
    scd2_first_valid_from: where the FIRST version of every id starts.

    Bronze does not say since when a seller has had its original address;
    the data simply begins. The first version is therefore treated as "true
    for as long as we know", which means from before the first sale
    (2016-09-04). 1900-01-01 is far enough back to be obviously artificial.
    Dating it by its load time instead (December 2026) would put every sale
    before the first version, and no sale would match anything.
#}
{% macro scd2_first_valid_from() -%}
    date '1900-01-01'
{%- endmacro %}

{#
    scd2_open_valid_to: where the CURRENT version of every id ends, meaning
    "not ended yet".

    The other common choice is null (dbt snapshots use it by default). A far
    future date was chosen because of the join the fact table does:

        purchase_date >= valid_from and purchase_date < valid_to

    With a real date this works as it stands. With null it does not: a
    comparison with null is neither true nor false, so the current version
    would match no sale unless every query remembered to write
    coalesce(valid_to, <something>). A date also lets the column be declared
    not_null and lets "no gap" be tested as "this valid_to equals the next
    valid_from". The price is that the date is a made-up value: never
    display it or compute a duration with it; filter on is_current instead.
#}
{% macro scd2_open_valid_to() -%}
    date '9999-12-31'
{%- endmacro %}
