# Windows PowerShell helper to start WappPress Pro Pure Python Backend
$ErrorActionPreference = "Stop"

$BackendDir = Split-Path -Parent $PSScriptRoot
Set-Location $BackendDir

if (-not $env:PORT) {
    $env:PORT = "10000"
}

Write-Host "Starting WappPress Pro Python Backend on http://0.0.0.0:$($env:PORT) ..." -ForegroundColor Cyan
python server.py
