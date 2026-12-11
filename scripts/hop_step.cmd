#!/bin/sh
:; exec "$(dirname "$0")/hop_step.sh" "$@"
@echo off
rem Cross-platform wrapper (polyglot): macOS/Linux run line 2 via the shebang
rem and hand over to hop_step.sh; Windows' cmd ignores line 1/2 and continues here.
setlocal
set "ROOT=%~dp0.."
set "PYTHONUTF8=1"
cd /d "%ROOT%"
if exist "%ROOT%\.venv\Scripts\python.exe" (
    set "PY=%ROOT%\.venv\Scripts\python.exe"
) else (
    set "PY=python"
)
"%PY%" -m etl.cli %*
exit /b %ERRORLEVEL%
