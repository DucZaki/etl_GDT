@echo off
setlocal
call "C:\Users\minhd\apache-hop-2.20.0\hop\hop-run.bat" -j etl -r local -f "%~dp0..\workflows\scheduled_etl.hwf" %*
