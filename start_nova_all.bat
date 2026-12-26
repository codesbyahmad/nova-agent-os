@echo off
rem All-in-one N.O.V.A. launch: Hub + HUD + Command Deck in the default browser.
setlocal
set "ROOT=%~dp0"
set "PY=%NOVA_PYTHON%"
if not defined PY set "PY=%ROOT%hub\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%ROOT%venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\nova_agent_os\hub\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%ROOT%scripts\nova_launcher.py" start --browser %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
endlocal & exit /b %RC%
