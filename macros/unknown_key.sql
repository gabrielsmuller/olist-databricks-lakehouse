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

    Why a macro for one literal: the value is written in five models (the
    three dimensions, the fact and obt_orders). If it were typed by hand in
    each, changing it in one place would silently disconnect the fact from the
    unknown rows.

    When it is actually used. Bronze and staging have relationships tests
    saying that every item's product and seller, and every order's customer
    record, exist. A plain
    `dbt build` runs those first and SKIPS the models downstream of a failed
    test, so the marts are not rebuilt on broken data and no row reaches the
    unknown member. The unknown member only comes into play when the marts
    are built WITHOUT those tests: `dbt build --select marts` or `dbt run`.
    It is a safety net for those runs, not the first line of defence.

    The incremental fact adds a reason to care: later runs only revisit
    orders with new bronze rows, so a row stored with '-1' would keep it
    even after the dimension has caught up. The fact therefore re-selects,
    on every run, the orders that hold '-1' in any key and looks them up
    again (the last branch of changed_orders in fct_order_items.sql). A row
    that landed on '-1' because the fact was built before its dimensions is
    repaired by the next run; a row whose customer, product or seller is
    really missing is recomputed every time and stays on '-1'.

    In the type 2 dimensions (dim_seller, dim_product) the unknown member is
    one more "version": valid from scd2_first_valid_from() to
    scd2_open_valid_to() and current, so it passes the same range tests as
    every real seller and product.
#}
{% macro unknown_key() -%}
    '-1'
{%- endmacro %}
