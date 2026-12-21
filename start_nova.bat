@echo off
title N.O.V.A. Agent OS v5.0 — Hyperion Neural Hub
cd /d "%~dp0hub"
echo.
echo   ====================================================
echo    N.O.V.A. AGENT OS v5.0 // HYPERION NEURAL HUB
echo    Holodeck HUD: http://127.0.0.1:8000
echo   ====================================================
echo.
start "" "http://127.0.0.1:8000"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
pause
