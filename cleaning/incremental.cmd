@echo off
setlocal
set "ETL_PYTHON=python"
if exist "%~dp0..\.venv\Scripts\python.exe" set "ETL_PYTHON=%~dp0..\.venv\Scripts\python.exe"
"%ETL_PYTHON%" -X utf8 "%~dp0incremental.py" %*
exit /b %ERRORLEVEL%
