@echo off
setlocal
set "HOP_AUDIT_GUI=%USERPROFILE%\.hop\audit\hop-gui"
if not exist "%HOP_AUDIT_GUI%" mkdir "%HOP_AUDIT_GUI%"
> "%HOP_AUDIT_GUI%\last-projects.list" echo {"names":["etl","default"]}
call "C:\Users\minhd\apache-hop-2.20.0\hop\hop-gui-nolog.bat"
endlocal
