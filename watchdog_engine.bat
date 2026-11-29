@echo off
REM ENGINE WATCHDOG (2026-10-22): the live engine died repeatedly within
REM minutes of a start - no crash in the event log, no OOM (20 GB free),
REM no ATEXIT -> it was terminated externally. This watchdog restarts the
REM engine (headless, logged) whenever port 8001 stops listening.
REM
REM HEARTBEAT MARKER + STOP MODE (2026-10-23): the loop rewrites the marker
REM file on every pass. A marker younger than 90 s means another watchdog is
REM on duty and a second instance exits; an older marker is a crashed
REM leftover and is taken over. "watchdog_engine.bat stop" removes the
REM marker and the loop exits within one pass. start_hivemind.bat calls
REM stop before a manual start: the 20 s loop window used to re-grab port
REM 8001 right after the kill and the fresh foreground instance crashed
REM with winerror 10048 (live, 2026-10-23).
REM Linear flow, no parenthesized blocks: the powershell expressions carry
REM parentheses that terminate a batch if-block (live parse error).
setlocal EnableExtensions
cd /d "%~dp0"
REM PORT-FROM-SETTINGS (audit 2026-11-03): the watchdog watched a hardcoded
REM 8001 while the installer supports a custom server_port; a healthy engine
REM on another port looked dead and was restarted every 20 s.
set "PORT=8001"
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "try { if (Test-Path 'settings.json') { $s = Get-Content 'settings.json' -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json; if ($s.server_port) { [int]$s.server_port } } } catch {}"`) do set "PORT=%%P"
set "WDDIR=%LOCALAPPDATA%\HiveMindGateway"
if not exist "%WDDIR%" mkdir "%WDDIR%" >nul 2>&1
set "WDLOG=%WDDIR%\watchdog.log"
set "WDMARK=%WDDIR%\watchdog.marker"

if /i not "%~1"=="stop" goto maybe_takeover
if exist "%WDMARK%" del "%WDMARK%" >nul 2>&1
if exist "%WDDIR%" echo [%date% %time%] watchdog stop requested - marker removed >> "%WDLOG%"
exit /b 0

:maybe_takeover
if not exist "%WDMARK%" goto duty
powershell -NoProfile -Command "if (((Get-Date) - (Get-Item -LiteralPath $env:WDMARK).LastWriteTime).TotalSeconds -lt 90) { exit 1 }" >nul 2>&1
if errorlevel 1 goto already_running
goto duty

:already_running
echo [%date% %time%] watchdog already on duty (fresh marker) - exiting >> "%WDLOG%"
exit /b 0

:duty
echo watchdog on duty [%date% %time%] > "%WDMARK%"
echo [%date% %time%] watchdog started >> "%WDLOG%"
set /a WD_FAILS=0
set /a WD_MAX_FAILS=10

:loop
if not exist "%WDMARK%" goto stopped
echo [%date% %time%] > "%WDMARK%"
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }" >nul 2>&1
if errorlevel 1 goto healthy
set /a WD_FAILS+=1
if %WD_FAILS% GTR %WD_MAX_FAILS% goto max_restarts
echo [%date% %time%] engine down on %PORT% - restarting (headless, attempt %WD_FAILS%/%WD_MAX_FAILS%) >> "%WDLOG%"
set "WDHEAD=%~dp0start_engine_headless.bat"
powershell -NoProfile -Command "Start-Process -FilePath $env:WDHEAD -WorkingDirectory $PWD.Path -WindowStyle Hidden" >nul 2>&1
echo [%date% %time%] engine restart launched (headless) - watchdog stays on duty >> "%WDLOG%"
goto wait

:healthy
set /a WD_FAILS=0

:wait
ping -n 21 127.0.0.1 >nul 2>&1
goto loop

:max_restarts
echo [%date% %time%] watchdog halted after %WD_MAX_FAILS% consecutive restart attempts - manual check required >> "%WDLOG%"
if exist "%WDMARK%" del "%WDMARK%" >nul 2>&1
exit /b 1

:stopped
echo [%date% %time%] watchdog stop requested (marker gone) - exiting >> "%WDLOG%"
exit /b 0
