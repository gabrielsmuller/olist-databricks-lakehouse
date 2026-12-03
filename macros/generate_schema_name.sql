{#
    dbt calls this macro for every model, seed and snapshot to decide which
    schema it is built in. Defining a macro with this exact name in the project
    overrides dbt's built-in version.

    The rule is "bare medallion names only where they are explicitly allowed":

      target      +schema     built in
      ----------  ----------  ------------------------------------------
      prod        silver      silver
      dev         silver      dev_silver
      ci          silver      <DBT_CI_SCHEMA>_silver, e.g. ci_pr42_silver
      (any)       (not set)   <target schema>  (from profiles.yml)

    Only the targets listed in bare_schema_targets write to the real silver,
    gold and snapshots schemas. Every other target, including one added later
    under a new name, gets its target schema as a prefix. A forgotten or
    renamed target therefore lands in a sandbox, never on top of the schemas
    the dashboard reads.

    dev is prefixed on purpose. This is a single-user project, so dev and prod
    could have shared schemas, but then a half-finished local change would
    overwrite the tables the scheduled job and the dashboard depend on.

    Sources are not affected: a source names its schema itself (bronze), and
    dbt never passes sources through this macro. So dev, ci and prod all read
    the same bronze tables.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}

    {%- set bare_schema_targets = ['prod'] -%}

    {%- if custom_schema_name is none -%}

        {{ target.schema | trim }}

    {%- elif target.name in bare_schema_targets -%}

        {{ custom_schema_name | trim }}

    {%- else -%}

        {{ target.schema | trim }}_{{ custom_schema_name | trim }}

    {%- endif -%}

{%- endmacro %}
