# Loads KEY=VALUE lines from .env into the current PowerShell session.
# Dot-source it so the variables stay in your session:
#     . .\scripts\load-env.ps1
# They last until you close the terminal; nothing is written to the registry.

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
    $value = "$value".Trim().Trim('"').Trim("'")

    if ($value -eq '') { return }

    Set-Item -Path "Env:$name" -Value $value
    Write-Host "set $name"
}
