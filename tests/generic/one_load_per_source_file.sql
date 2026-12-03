{#
    A generic test: a reusable, parameterised query that returns the rows that
    break a rule. dbt passes the table under test as `model`; zero rows back
    means the test passes. Files in tests/generic/ are picked up automatically
    and used by name in a .yml file, like the built-in unique and not_null.

    The rule here: every landing file was loaded exactly once.

    All rows of one file are written by a single COPY INTO statement, so they
    share one _ingested_at. A file whose rows carry two different _ingested_at
    values was loaded twice, which means every one of its rows is duplicated.

    This matters most for tables where a duplicate cannot be seen any other
    way. geolocation has no key and legitimately contains repeated rows, so a
    uniqueness test cannot tell a double load from normal data. This can.
#}
{% test one_load_per_source_file(model) %}

select
    _source_file,
    count(distinct _ingested_at) as times_loaded
from {{ model }}
group by _source_file
having count(distinct _ingested_at) > 1

{% endtest %}
