# Proves that the incremental fact equals a rebuild from scratch.
#
#     . .\scripts\load-env.ps1
#     .\scripts\verify-incremental.ps1
#
# An incremental model is only correct if, at any moment, the table it has
# been adding to is the table a full rebuild would produce. This script
# checks exactly that, without touching the table under test:
#
#   1. Builds everything the fact reads, and the fact itself, from scratch
#      into a throwaway set of schemas (verify_silver, verify_gold) using the
#      `ci` target, with --full-refresh, so the fact there is by definition a
#      full build. Bronze is shared by every target, so both
#      builds read the same raw rows.
#   2. Compares dev_gold.fct_order_items (built incrementally, run after run)
#      with verify_gold.fct_order_items: row counts, and a checksum of every
#      column of every row (macros/assert_same_rows.sql).
#   3. Drops the throwaway schemas (macros/drop_ci_schemas.sql).
#
# Exit code 0 means equal. Anything else means the tables differ or a step
# failed; the output says which.
#
# Why not simply run `dbt build --full-refresh` on dev and compare before and
# after? Because that replaces the table under test. Every later incremental
# run would then start from a fresh rebuild, and the check would stop
# exercising the thing it is meant to check.
#
# Cost: one build of about 25 small models on the warehouse, one or two
# minutes. Run it after landing data, not on every build.

param(
    # Schema prefix of the throwaway build. Becomes <Prefix>_silver, <Prefix>_gold.
    [string] $Prefix = 'verify',
    # The schema holding the incremental table to check.
    [string] $IncrementalSchema = 'dev_gold',
    # Keep the throwaway schemas afterwards, to look at them.
    [switch] $Keep
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$dbt = Join-Path $repo '.venv\Scripts\dbt.exe'
if (-not (Test-Path $dbt)) { $dbt = 'dbt' }

# The ci target reads its schema prefix from this variable (profiles.yml).
$env:DBT_CI_SCHEMA = $Prefix

function Invoke-Dbt {
    & $dbt @args --profiles-dir $repo --project-dir $repo
    if ($LASTEXITCODE -ne 0) { throw "dbt $($args -join ' ') failed with exit code $LASTEXITCODE." }
}

try {
    # --full-refresh on both commands is what makes this a rebuild from
    # scratch for certain. The throwaway schemas are normally empty, and then
    # the flag changes nothing. But if an earlier run left them behind (-Keep,
    # or a cleanup that failed), the fact there would exist, this run would
    # be INCREMENTAL too, and the script would compare one incremental table
    # with another and could pass when it should not.

    # The seed first: the versioned dimensions read change_batches.
    Invoke-Dbt seed --target ci --full-refresh

    # "+fct_order_items" = the fact and everything upstream of it. `run`, not
    # `build`: this is a copy to compare against, the tests run on dev.
    Invoke-Dbt run --target ci --select '+fct_order_items' --full-refresh

    $compare = "{a: $IncrementalSchema.fct_order_items, b: ${Prefix}_gold.fct_order_items, key: order_item_key}"
    Invoke-Dbt run-operation assert_same_rows --target ci --args $compare
}
finally {
    if (-not $Keep) {
        & $dbt run-operation drop_ci_schemas --target ci --profiles-dir $repo --project-dir $repo
    }
}
