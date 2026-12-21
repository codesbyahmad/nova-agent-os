$ErrorActionPreference = "Stop"
$HubDir = Join-Path $PSScriptRoot "hub"
Set-Location $HubDir
Write-Host ""
Write-Host "  ====================================================" -ForegroundColor Cyan
Write-Host "   N.O.V.A. AGENT OS v5.0 // HYPERION NEURAL HUB" -ForegroundColor Cyan
Write-Host "   Command Deck: http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "  ====================================================" -ForegroundColor Cyan
Write-Host ""
Start-Process "http://127.0.0.1:8000"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
