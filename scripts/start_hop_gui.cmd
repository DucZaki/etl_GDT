@echo off
setlocal
set "ROOT=%~dp0.."
set "HOP_HOME=C:\Users\minhd\apache-hop-2.20.0\hop"

cd /D "%HOP_HOME%"
if exist "%USERPROFILE%\.hop\hop-env.cmd" call "%USERPROFILE%\.hop\hop-env.cmd"

if not "%HOP_JAVA_HOME%"=="" (
    set "_HOP_JAVA=%HOP_JAVA_HOME%\bin\javaw.exe"
) else if not "%JAVA_HOME%"=="" (
    set "_HOP_JAVA=%JAVA_HOME%\bin\javaw.exe"
) else (
    set "_HOP_JAVA=javaw"
)

set "_HOP_OPTIONS=%HOP_OPTIONS%"
if "%_HOP_OPTIONS%"=="" set _HOP_OPTIONS=-Xmx2048m
if not "%HOP_AUDIT_FOLDER%"=="" (
  set _HOP_OPTIONS=%_HOP_OPTIONS% -DHOP_AUDIT_FOLDER="%HOP_AUDIT_FOLDER%"
) else (
  set _HOP_OPTIONS=%_HOP_OPTIONS% -DHOP_AUDIT_FOLDER=.\audit
)
if not "%HOP_CONFIG_FOLDER%"=="" (
  set _HOP_OPTIONS=%_HOP_OPTIONS% -DHOP_CONFIG_FOLDER="%HOP_CONFIG_FOLDER%"
)
set _HOP_OPTIONS=%_HOP_OPTIONS% -DHOP_PLATFORM_OS=Windows -DHOP_PLATFORM_RUNTIME=GUI -DHOP_AUTO_CREATE_CONFIG=Y
set _HOP_OPTIONS=%_HOP_OPTIONS% --add-opens java.xml/jdk.xml.internal=ALL-UNNAMED --add-opens java.base/java.lang=ALL-UNNAMED --add-opens java.base/java.lang.invoke=ALL-UNNAMED --add-opens java.base/java.lang.reflect=ALL-UNNAMED --add-opens java.base/java.io=ALL-UNNAMED --add-opens java.base/java.net=ALL-UNNAMED --add-opens java.base/java.nio=ALL-UNNAMED --add-opens java.base/java.util=ALL-UNNAMED --add-opens java.base/java.util.concurrent=ALL-UNNAMED --add-opens java.base/java.util.concurrent.atomic=ALL-UNNAMED --add-opens java.base/sun.nio.ch=ALL-UNNAMED --add-opens java.base/sun.nio.cs=ALL-UNNAMED --add-opens java.base/sun.security.action=ALL-UNNAMED --add-opens java.base/sun.util.calendar=ALL-UNNAMED --add-opens java.security.jgss/sun.security.krb5=ALL-UNNAMED --add-exports java.base/sun.nio.ch=ALL-UNNAMED

start "Apache Hop" "%_HOP_JAVA%" -classpath "lib\core\*;lib\swt\win64\*" -Djava.library.path=lib\core %_HOP_OPTIONS% org.apache.hop.ui.hopgui.HopGui "%ROOT%\workflows\main_etl.hwf" "%ROOT%\workflows\scheduled_etl.hwf" "%ROOT%\pipelines\preview_databases.hpl"
endlocal
