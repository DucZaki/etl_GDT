@echo off
setlocal
set "ROOT=%~dp0.."
set "PYTHONUTF8=1"
if exist "%ROOT%\.venv\Scripts\python.exe" (
    set "PY=%ROOT%\.venv\Scripts\python.exe"
) else (
    set "PY=python"
)
"%PY%" -m etl.cli %*
exit /b %ERRORLEVEL%
