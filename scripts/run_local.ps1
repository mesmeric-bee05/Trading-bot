# Start Breezy Trading Bot locally on Windows with the dashboard.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$venvPython = Join-Path ".venv" "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating Python virtual environment..."
    & $python -m venv .venv
}
$ready = $false
try { & $venvPython -c "import fastapi, uvicorn, ccxt" 2>$null; $ready = ($LASTEXITCODE -eq 0) } catch {}
if (-not $ready) {
    Write-Host "Installing dependencies (first run only)..."
    & $venvPython -m pip install -q --upgrade pip
    & $venvPython -m pip install -q -e ".[api,live]"
}

$envFile = ".env.local"
if (-not (Test-Path $envFile)) {
    Write-Host "Creating .env.local with fresh secrets..."
    $gen = & $venvPython -c @"
import secrets
print(secrets.token_urlsafe(48))
print(secrets.token_urlsafe(48))
print(secrets.token_urlsafe(12))
"@
    $master, $apiSecret, $password = $gen
    @"
BREEZY_MASTER_KEY=$master
BREEZY_API_SECRET=$apiSecret
BREEZY_USERS=admin:tenant-demo:admin:$password
BREEZY_DATA_DIR=data
"@ | Set-Content -Path $envFile -Encoding utf8
}

Get-Content $envFile | ForEach-Object {
    if ($_ -match '^([^=]+)=(.*)$') { Set-Item -Path "Env:$($matches[1])" -Value $matches[2] }
}
if (-not $env:PORT) { $env:PORT = "8000" }
$adminPassword = ""
foreach ($part in $env:BREEZY_USERS.Split(";")) {
    $bits = $part.Trim().Split(":", 4)
    if ($bits.Length -eq 4 -and $bits[0] -eq "admin") { $adminPassword = $bits[3] }
}

Write-Host ""
Write-Host "Breezy Trading Bot is starting."
Write-Host "Dashboard:  http://127.0.0.1:$($env:PORT)/"
Write-Host "API docs:   http://127.0.0.1:$($env:PORT)/docs"
Write-Host "Username:   admin"
Write-Host "Password:   $adminPassword"
Write-Host "Secrets are stored only in .env.local (not committed)."
Write-Host "Press Ctrl+C to stop."
Write-Host ""
& (Join-Path ".venv" "Scripts\breezy.exe") serve --host 127.0.0.1 --port $env:PORT
