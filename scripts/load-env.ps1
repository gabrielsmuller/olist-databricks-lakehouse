# Loads KEY=VALUE lines from .env into the current PowerShell session.
# Dot-source it so the variables stay in your session:
#     . .\scripts\load-env.ps1
# They last until you close the terminal; nothing is written to the registry.
#
# Accepted lines:
#     NAME=value
#     NAME=value   # trailing comment (needs a space before the #)
#     NAME="value with # or spaces"    (single quotes work too)
# Blank lines, comment lines and names with an empty value are skipped.

$envFile = Join-Path (Split-Path $PSScriptRoot -Parent) '.env'

if (-not (Test-Path $envFile)) {
    Write-Error "No .env file found at $envFile. Copy .env.example to .env and fill it in."
    return
}

Get-Content $envFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -eq '' -or $line.StartsWith('#')) { return }

    $name, $value = $line -split '=', 2
    $name = $name.Trim()
    $value = "$value".Trim()

    if ($value -match '^"([^"]*)"' -or $value -match "^'([^']*)'") {
        # Quoted: keep exactly what is between the quotes, # included.
        $value = $Matches[1]
    }
    else {
        # Unquoted: drop a trailing comment (whitespace, then #).
        $value = ($value -replace '\s+#.*$', '').Trim()
        if ($value.StartsWith('#')) { $value = '' }
    }

    if ($value -eq '') { return }

    Set-Item -Path "Env:$name" -Value $value
    Write-Host "set $name"
}
