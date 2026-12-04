{#
    Macros are reusable SQL snippets. dbt expands them into plain SQL before
    anything reaches the warehouse, so they cost nothing at run time. Open
    target/compiled/ after a run to see the SQL a model really became.

    These three keep text normalisation identical in every staging model. If the
    rule lived in each model as copy-pasted SQL, two models would sooner or
    later clean the same city name in two different ways and stop joining.
#}

{#
    clean_text: trim, collapse runs of whitespace to one space, lower-case,
    and turn an empty result into null.

    Why each step: the raw data has 'sao  paulo' (two spaces) and 'salvador '
    (trailing space), which are the same city as 'sao paulo' and 'salvador'
    but do not compare equal. Empty-after-trim becomes null so that "no value"
    has exactly one representation.

    The backslash is doubled because this is a SQL string literal, where a
    backslash starts an escape: '\\s+' in SQL is the regex \s+ (whitespace,
    one or more). A single backslash would be swallowed and the pattern would
    become 's+', quietly eating the letter s.
#}
{% macro clean_text(column) -%}
    nullif(lower(trim(regexp_replace({{ column }}, '\\s+', ' '))), '')
{%- endmacro %}

{#
    trim_whitespace: remove whitespace of ANY kind from both ends, and turn an
    empty result into null. Case and everything inside the text are kept.

    For free text such as review comments. SQL's trim() removes spaces only,
    and 1,324 review comments in the full dataset end in a line break (1,096
    of them in the months loaded so far), which trim() would leave in place. The regex means "whitespace at the start, or whitespace at the
    end"; \s covers spaces, tabs and line breaks.
#}
{% macro trim_whitespace(column) -%}
    nullif(regexp_replace({{ column }}, '^\\s+|\\s+$', ''), '')
{%- endmacro %}

{#
    strip_accents: replace accented Latin letters with their plain form.

    Customer and seller cities are (almost all) written without accents, while
    geolocation mixes 'são paulo' and 'sao paulo' for the same place. Removing
    accents lets the spellings be counted together.

    Two forms of accent exist in the data, hence two steps:
      1. combining marks: a plain letter followed by a separate accent
         character (one seller city is typed this way). The regex \p{M}
         matches those marks and removes them.
      2. precomposed letters: a single character such as 'ã'. translate()
         swaps each character of the second argument for the character at the
         same position in the third.

    Apply after clean_text (the list below is lower-case only).
#}
{% macro strip_accents(expression) -%}
    translate(
        regexp_replace({{ expression }}, '\\p{M}', ''),
        'áàâãäéèêëíìîïóòôõöúùûüçñ',
        'aaaaaeeeeiiiiooooouuuucn'
    )
{%- endmacro %}
