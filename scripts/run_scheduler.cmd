@echo off
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
"%ROOT%\.venv\Scripts\python.exe" -m etl.cli sync-config
if errorlevel 1 exit /b %errorlevel%
"%ROOT%\.venv\Scripts\python.exe" "%ROOT%\scripts\scheduler.py" %*
endlocal
