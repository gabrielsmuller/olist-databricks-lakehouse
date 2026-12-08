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
# Exit code 0 means equal. Exit code 1 means the tables differ, a step
# failed, or the script refused its arguments; the output says which. The
# script ends with an explicit `exit`, so $LASTEXITCODE is right however it
# is called (typed at a prompt, from another script, or by a scheduler).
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

# GUARD, before anything is run. The prefix decides which schemas this
# script REPLACES: the ci target builds into <Prefix>_silver and
# <Prefix>_gold. With -Prefix dev that would be dev_silver and dev_gold: the
# rebuild would overwrite the very table under test, and the comparison
# would then be the table against itself, which is always "equal". So the
# prefix must start with "verify" (which also rules out dev, prod and an
# empty one), and the throwaway fact must not be the table being checked.
if ($Prefix -cnotmatch '^verify(_[a-z0-9]+)*$') {
    Write-Host "Refused: -Prefix '$Prefix'. The throwaway schemas are replaced and then dropped, so the prefix must be 'verify', optionally followed by _parts of lower-case letters and digits (verify_2)."
    exit 1
}
if ("${Prefix}_gold" -eq $IncrementalSchema) {
    Write-Host "Refused: the throwaway build would go to ${Prefix}_gold, which is the schema under test. The table would be compared with itself."
    exit 1
}

# The ci target reads its schema prefix from this variable (profiles.yml).
$env:DBT_CI_SCHEMA = $Prefix

function Invoke-Dbt {
    & $dbt @args --profiles-dir $repo --project-dir $repo
    if ($LASTEXITCODE -ne 0) { throw "dbt $($args -join ' ') failed with exit code $LASTEXITCODE." }
}

$failure = $null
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
catch {
    # Remember the failure and carry on to the cleanup. Letting the error
    # travel on would leave the exit code to whatever ran last, and that is
    # the cleanup below, which succeeds.
    $failure = "$_"
}

if (-not $Keep) {
    try { Invoke-Dbt run-operation drop_ci_schemas --target ci }
    catch { if (-not $failure) { $failure = "Cleanup failed: $_" } }
}

if ($failure) {
    Write-Host "FAILED: $failure"
    exit 1
}
exit 0
