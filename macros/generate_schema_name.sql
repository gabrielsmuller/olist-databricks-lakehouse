{#
    dbt calls this macro for every model, seed and snapshot to decide which
    schema it is built in. Defining a macro with this exact name in the project
    overrides dbt's built-in version.

    The built-in version returns "<target schema>_<custom schema>", e.g.
    "default_silver". This project wants the medallion names as they are:

      target     +schema     built in
      ---------  ----------  -----------------------------
      dev        silver      silver
      dev        (not set)   <target schema>   (from profiles.yml)
      ci         silver      <target schema>_silver, e.g. ci_pr42_silver

    The ci prefix keeps pull request builds away from the real schemas, and
    lets two pull requests build side by side.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}

    {%- if custom_schema_name is none -%}

        {{ target.schema | trim }}

    {%- elif target.name == 'ci' -%}

        {{ target.schema | trim }}_{{ custom_schema_name | trim }}

    {%- else -%}

        {{ custom_schema_name | trim }}

    {%- endif -%}

{%- endmacro %}
