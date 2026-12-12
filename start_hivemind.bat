@echo off
REM setlocal (audit 2026-10-24): without it, HIVEMIND_OPEN_BROWSER=1 leaks
REM into a calling shell when this bat is invoked via `call` ? a watchdog
REM started from that shell would then open a browser on every headless
REM engine restart.
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo       ___
echo    __/   \__
echo   /  \___/  \
echo   \__/   \__/
echo   /  \___/  \
echo   \__/   \__/
echo      \___/
echo.
echo    H I V E M I N D
REM Version lives in server.py - single source of truth (R5: plain title,
REM no build clutter; the byline is back).
set "HM_VER="
REM PATH-VIA-ENV (2026-11-04): '%~dp0server.py' inline broke on install paths
REM with an apostrophe (O'Brien) - the PowerShell single-quoted string ended
REM early and the version fell back to "dev". The env var carries any path.
set "HM_SERVER_PY=%~dp0core\version.py"
for /f "usebackq delims=" %%V in (`powershell -NoProfile -Command "(Select-String -Path $env:HM_SERVER_PY -Pattern 'HIVEMIND_VERSION\s*=\s*.([0-9][0-9.a-z-]*)').Matches[0].Groups[1].Value"`) do set "HM_VER=%%V"
if not defined HM_VER set "HM_VER=dev"
echo    by: Luzo ^| v%HM_VER%
echo    TIP: press Ctrl+K in the web UI to search every feature/setting
echo.

REM Find Python: venv first, then py -3.14 (resolved to a real path),
REM then known install locations. "%PY%" is always quote-safe this way.
REM PARSE-TIME-FIX (2026-11-04): this chain used to sit in one if/else block
REM where `if "%PY%"=="python"` read the PARSE-TIME value - the py -3.14
REM result was then overwritten by the Program Files fallbacks. Flattened to
REM top-level labels so every %PY% read sees the runtime value.
set "PY=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not "%PY%"=="python" goto py_found
py -3.14 --version >nul 2>&1
if errorlevel 1 goto py_known_paths
for /f "delims=" %%X in ('py -3.14 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%X"
:py_known_paths
if not "%PY%"=="python" goto py_found
if exist "C:\Program Files\Python314\python.exe" set "PY=C:\Program Files\Python314\python.exe"
if "%PY%"=="python" if exist "%LocalAppData%\Programs\Python\Python314\python.exe" set "PY=%LocalAppData%\Programs\Python\Python314\python.exe"
:py_found

"%PY%" --version >nul 2>&1
if errorlevel 1 (
    echo.
    echo  [ERROR] Python not found. Please run install.bat first.
    echo.
    echo  Press any key to continue... & pause >nul & exit /b 1
)
echo  [OK] Python: %PY%
echo.

REM PORT CHECK (2026-12-11): tools\port_check.py decides for this script,
REM start_hivemind.sh and run.py alike. Port: HIVEMIND_PORT > settings.json
REM "server_port" > 8001. Answers: free / hivemind (a HiveMind answers its
REM own /health) / other (another program has the port: start on the next
REM free one, which it prints) / full. Only a confirmed HiveMind may be
REM stopped here - an unrelated program on the port is never touched.
REM CALL-PREFIX: for /f runs the line via cmd /c, which strips the outer
REM quotes of a line that starts with a quote; "call" keeps both paths whole.
set "HM_PORT_STATE="
set "HM_PORT="
set "HM_PORT_PID="
set "HM_PORT_CHECK=%~dp0tools\port_check.py"
for /f "usebackq tokens=1-3" %%A in (`call "%PY%" "%HM_PORT_CHECK%"`) do (
    set "HM_PORT_STATE=%%A"
    set "HM_PORT=%%B"
    set "HM_PORT_PID=%%C"
)
if not defined HM_PORT set "HM_PORT=8001"
if "%HM_PORT_STATE%"=="full" goto port_full
REM run.py starts on exactly this port (for "other" the free one named above)
if defined HM_PORT_STATE set "HIVEMIND_PORT=%HM_PORT%"
if not "%HM_PORT_STATE%"=="hivemind" goto port_free

echo.
echo  [INFO] HiveMind is already running on port %HM_PORT%.
echo  [INFO] Open: http://localhost:%HM_PORT%
echo.
if "%HM_PORT_PID%"=="-" goto port_pid_unknown
choice /c YN /n /m "Stop it and start fresh? [Y/N] "
if errorlevel 2 goto port_keep

REM IDENTITY-GUARD (second check): the PID must still be a Python/uvicorn
REM HiveMind process - guards against a PID that was reused meanwhile.
powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process -Filter 'ProcessId=%HM_PORT_PID%' -ErrorAction SilentlyContinue; if (-not $p) { exit 1 }; if ($p.CommandLine -match 'server\.py|server:app|run\.py|hivemind') { exit 0 } else { exit 1 }"
if errorlevel 1 goto port_not_ours

REM WATCHDOG HANDSHAKE (audit M3): a headless watchdog would restart the old
REM engine within seconds and grab the port again. Stop it only now, after
REM "Y" - keeping the instance must keep its watchdog.
call "%~dp0watchdog_engine.bat" stop
echo  [..] Stopping PID %HM_PORT_PID% ...
taskkill /F /T /PID %HM_PORT_PID% >nul 2>&1
powershell -NoProfile -Command "Stop-Process -Id %HM_PORT_PID% -Force -ErrorAction SilentlyContinue"

REM KILL-WAIT: process death + socket release can take a second - poll.
REM HM_PORT_PID doubles as the "still occupied" marker and MUST be cleared
REM before every check, otherwise a freed port looks taken (stale PID).
set /a HM_KILL_WAIT=0
:kill_wait_loop
REM full path: Git's Unix tools in PATH bring a timeout.exe that rejects /t
"%SystemRoot%\System32\timeout.exe" /t 1 /nobreak >nul
set "HM_PORT_PID="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort %HM_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess; if ($c) { $c }"`) do set HM_PORT_PID=%%P
if not defined HM_PORT_PID goto port_free
set /a HM_KILL_WAIT+=1
if %HM_KILL_WAIT% lss 10 goto kill_wait_loop
echo  [WARN] Port %HM_PORT% is still in use (PID: %HM_PORT_PID%) - cannot start.
echo  Press any key to continue...
pause >nul
exit /b 1

:port_pid_unknown
echo  [INFO] Its process could not be identified. Close the other HiveMind
echo         window first, then start again.
echo  Press any key to continue...
pause >nul
exit /b 0

:port_keep
echo  [INFO] Kept the running instance. This window can be closed.
echo  Press any key to continue...
pause >nul
exit /b 0

:port_not_ours
echo  [WARN] PID %HM_PORT_PID% no longer looks like HiveMind - not stopping it.
echo  Press any key to continue...
pause >nul
exit /b 1

:port_full
echo.
echo  Press any key to continue...
pause >nul
exit /b 1

:port_free


REM Quick dependency check (installs missing packages on demand).
REM UV-CONSISTENCY (2026-09-09): uv-managed .venvs ship WITHOUT pip, so the
REM old `python -m pip` fallback was dead exactly when it was needed. Prefer
REM uv, fall back to pip only for legacy system-python setups.
"%PY%" -c "import httpx, fastapi, uvicorn, rich, pydantic, pypdf, keyring, tzdata" >nul 2>&1
if not errorlevel 1 goto deps_ok
echo  [..] Installing missing packages...
set "HM_UV="
where uv >nul 2>&1
if not errorlevel 1 set "HM_UV=uv"
if not defined HM_UV if exist "%USERPROFILE%\.local\bin\uv.exe" set "HM_UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined HM_UV if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "HM_UV=%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"
if defined HM_UV goto deps_uv
"%PY%" -m pip install httpx fastapi uvicorn rich pydantic pypdf keyring tzdata watchfiles pywin32 --quiet
goto deps_done
:deps_uv
"%HM_UV%" pip install --python "%PY%" httpx fastapi uvicorn rich pydantic pypdf keyring tzdata watchfiles pywin32 --quiet
:deps_done
if errorlevel 1 (
    echo  [WARN] Package install failed - trying to continue with a check.
) else (
    echo  [OK] Packages installed.
)
REM IMPORT-VERIFY (2026-10-16, 1.3.8 incident): pip/uv exit 0 proved nothing
REM - a fresh install reported "[OK] Packages installed" and crashed right
REM after with "ImportError: cannot import name 'ArgsKwargs' from
REM 'pydantic_core._pydantic_core' (unknown location)" (compiled .pyd
REM missing/quarantined). Verify the imports for real; one guided repair
REM attempt; abort with user steps if that fails too.
"%PY%" "%~dp0tools\env_check.py" --repair
if not errorlevel 1 goto deps_ok
echo.
echo  Press any key to continue... & pause >nul & exit /b 1
echo.
:deps_ok

REM STARTUP UPDATE CHECK (2026-10-31): one short notice when GitHub has a
REM newer build, then an explicit [Y/n]. The check is cached for 24h and is
REM silent when offline. HIVEMIND_NO_UPDATE_CHECK=1 skips it entirely;
REM HIVEMIND_UPDATE_CHECK_PRERELEASES=1 also offers pre-releases on stable
REM installs. Exit code 10 means update.bat applied a build - stop this
REM batch here instead of continuing to parse a file that may just have
REM been replaced.
if not defined HIVEMIND_NO_UPDATE_CHECK (
    "%PY%" "%~dp0tools\update_check.py"
    if errorlevel 11 (
        echo.
        echo  [ERROR] Update did not finish cleanly. Inspect the messages above
        echo          or run update.bat before starting HiveMind.
        echo.
        echo  Press any key to continue...
        pause >nul
        exit /b 1
    )
    if errorlevel 10 (
        echo.
        echo  [INFO] Update installed. Start HiveMind again to use it.
        echo.
        echo  Press any key to continue...
        pause >nul
        exit /b 0
    )
)

REM Hints when llama.cpp / models are missing:
if not exist "llama" (
    echo  [NOTE] Folder 'llama\' is missing - run install.bat first or
    echo         extract llama.cpp manually into it.
    echo.
)
REM Models available via: env HIVEMIND_MODELS_DIR > settings.json "models_dir"
REM > repo\models\ (non-empty) > models.json (absolute GGUF paths from setup_models.bat).
for /f "usebackq delims=" %%M in (`powershell -NoProfile -Command "$ok=$false; if ($env:HIVEMIND_MODELS_DIR) { $ok=$true }; if (Get-ChildItem -Path 'models' -Recurse -Filter '*.gguf' -ErrorAction SilentlyContinue | Select-Object -First 1) { $ok=$true }; try { $s=Get-Content 'settings.json' -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json; if ($s.models_dir) { $ok=$true } } catch {}; try { $j=Get-Content 'models.json' -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json; $n=0; foreach($p in $j.PSObject.Properties){ if(-not $p.Name.StartsWith('_') -and $p.Value) { $n++ } }; if ($n -gt 0) { $ok=$true } } catch {}; if ($ok) { '1' } else { '0' }"`) do set HM_HAS_MODELS=%%M
if not "%HM_HAS_MODELS%"=="1" (
    echo  [NOTE] No models configured. Run setup_models.bat, set
    echo         HIVEMIND_MODELS_DIR, or drop GGUFs into the models\ folder.
    echo.
)

echo  --------------------------------------------------------------
echo   HiveMind  ^>  http://localhost:%HM_PORT%   ^|   Ctrl+C to stop
echo  --------------------------------------------------------------
echo.

REM [7b] MOVED (2026-10-06, owner): the gateway no longer auto-starts
REM with the engine. It starts when toggled in the UI (Telegram panel,
REM "Enabled" switch starts/stops the process) or via the Start button
REM there / start_gateway.bat. No gateway.toml probing here anymore.
REM UX (2026-10-24): the interactive launcher asks the server to open the
REM browser once it is up (server-side, env-gated - headless watchdog
REM restarts never set this).
set "HIVEMIND_OPEN_BROWSER=1"
"%PY%" run.py
if errorlevel 1 (
    echo.
    echo  [ERROR] HiveMind crashed. Read the error message above.
    echo.
    echo  Press any key to continue...
    pause >nul
)
echo  [INFO] Server stopped. This window can be closed.
pause >nul

