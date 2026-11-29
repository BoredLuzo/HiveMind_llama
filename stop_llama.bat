@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "AUTO_YES="
if /i "%~1"=="/y" set "AUTO_YES=1"
if /i "%~1"=="-y" set "AUTO_YES=1"
if /i "%~1"=="--yes" set "AUTO_YES=1"

echo.
echo  +=============================================================+
echo  ^|    HIVEMIND - STOP SERVER ^& LLAMA                           ^|
echo  ^|    Stops HiveMind and kills ALL llama.cpp servers           ^|
echo  +=============================================================+
echo.
echo  What this does:
echo    1) Stops the HiveMind server and watchdog (if running).
echo    2) Kills ALL llama.cpp server processes (frees up VRAM).
echo.

if not defined AUTO_YES (
    choice /c YN /n /m "Stop HiveMind and all llama.cpp server processes now? [Y/N] "
    if errorlevel 2 (
        echo.
        echo  Aborted - nothing was stopped.
        echo.
        exit /b 0
    )
    echo.
)

REM Resolve server port: settings.json "server_port" (set by install.bat), default 8001.
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$j = Get-Content 'settings.json' -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json; if ($j.server_port) { $j.server_port } else { '8001' }"`) do set HM_PORT=%%P
if not defined HM_PORT set "HM_PORT=8001"

REM 1) Stop watchdog (if any) so it cannot respawn HiveMind or llama-server.
for /f "usebackq delims=" %%W in (`powershell -NoProfile -Command "$ws = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'watchdog_engine\.bat' }; foreach ($w in $ws) { try { taskkill /F /T /PID $w.ProcessId 2>$null | Out-Null } catch {}; Write-Output $w.ProcessId }"`) do set "WD_STOPPED=1"
if defined WD_STOPPED (
    echo  [OK] HiveMind watchdog stopped.
)

REM 2) Stop HiveMind server listening on HM_PORT (verified via Win32_Process CommandLine).
set "SRV_STOPPED="
for /f "usebackq delims=" %%X in (`powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort %HM_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess; if ($c) { $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c) -ErrorAction SilentlyContinue; if ($p -and ($p.CommandLine -match 'server\.py|run\.py|hivemind')) { taskkill /F /T /PID $c 2>$null | Out-Null; Stop-Process -Id $c -Force -ErrorAction SilentlyContinue; Write-Output 'yes' } }"`) do set "SRV_STOPPED=1"
if defined SRV_STOPPED (
    echo  [OK] HiveMind server stopped.
    timeout /t 1 /nobreak >nul
) else (
    echo  [INFO] HiveMind server was not running.
)
echo.

REM 3) Kill ALL llama.cpp server processes (fast image kill + Win32_Process sweep + verification).
set "LLAMA_KILLED=0"
set "LLAMA_LEFT=0"
taskkill /F /IM llama-server.exe /T >nul 2>&1
if not errorlevel 1 set "LLAMA_KILLED=1"

for /f "usebackq tokens=1,2 delims= " %%A in (`powershell -NoProfile -Command "$k = 0; $procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { ($_.Name -match '^llama[-_]server.*\.exe$') -or (($_.Name -notmatch '^(powershell|pwsh|cmd|conhost|python|pythonw)\.exe$') -and (($_.ExecutablePath -match 'llama[-_]server') -or ($_.CommandLine -match 'llama[-_]server'))) }); foreach ($p in $procs) { try { taskkill /F /T /PID $p.ProcessId 2>$null | Out-Null } catch {}; try { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue } catch {}; $k++ }; Start-Sleep -Milliseconds 300; $left = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { ($_.Name -match '^llama[-_]server.*\.exe$') -or (($_.Name -notmatch '^(powershell|pwsh|cmd|conhost|python|pythonw)\.exe$') -and (($_.ExecutablePath -match 'llama[-_]server') -or ($_.CommandLine -match 'llama[-_]server'))) }).Count; Write-Output ($k.ToString() + ' ' + $left.ToString())"`) do (
    if not "%%A"=="0" set "LLAMA_KILLED=1"
    set "LLAMA_LEFT=%%B"
)

if not "%LLAMA_LEFT%"=="0" (
    echo  [WARN] %LLAMA_LEFT% llama-server process^(es^) could not be terminated.
    echo  [HINT] Right-click stop_llama.bat and choose Run as Administrator.
) else if "%LLAMA_KILLED%"=="1" (
    echo  [OK] All llama.cpp server processes stopped.
) else (
    echo  [INFO] No llama.cpp server process was running.
)

echo.
if "%LLAMA_LEFT%"=="0" (
    echo  Done. VRAM has been released.
) else (
    echo  Finished with warnings - some llama.cpp processes are still running.
)
echo.
if not defined HIVEMIND_NO_PAUSE (
    echo  Press any key to continue...
    pause >nul
)
