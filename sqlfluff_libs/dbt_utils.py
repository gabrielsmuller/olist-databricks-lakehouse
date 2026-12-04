"""Stand-ins for dbt_utils macros, used ONLY by sqlfluff when it lints.

Why this file exists
--------------------
sqlfluff's "jinja" templater renders each model offline before linting it. It
knows dbt's built-ins (ref, source, config) and this project's own macros in
macros/, but not macros that come from a dbt package. A model that calls
dbt_utils.generate_surrogate_key() would therefore fail to render, and the
linter would report a templating error instead of checking the SQL.

.sqlfluff points `library_path` at this folder. sqlfluff imports every module
here and exposes it to Jinja under the module's name, so `dbt_utils.<name>`
resolves to the functions below while linting.

dbt itself never reads this file. When dbt compiles a model it uses the real
macro from dbt_packages/dbt_utils. The stand-in only has to produce SQL of the
same SHAPE, so that the linter sees a valid expression in the right place.
"""


def generate_surrogate_key(field_list):
    """Same shape as the real macro: md5 over the fields joined with '-'.

    The real macro also replaces nulls with a placeholder; that detail does
    not matter to a linter.
    """
    fields = ", '-', ".join(f"cast({field} as string)" for field in field_list)
    return f"md5(concat({fields}))"
