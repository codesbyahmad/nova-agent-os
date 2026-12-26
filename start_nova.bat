@echo off
setlocal
title N.O.V.A. Agent OS v5.0 - Hyperion Launcher
set "ROOT=%~dp0"
set "PY=%NOVA_PYTHON%"
if not defined PY set "PY=%ROOT%hub\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%ROOT%venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\nova_agent_os\hub\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" "%ROOT%scripts\nova_launcher.py" start %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo N.O.V.A. launcher exited with code %RC%.
  pause
)
endlocal & exit /b %RC%
