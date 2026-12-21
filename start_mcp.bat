@echo off
setlocal
:: Starts the HiveMind MCP HTTP server on port 8090 (no conflict with llama slots from 8101).
:: Used by the IntelliJ AI Assistant.
::
:: Security hardening (2026-08-24, Tier 0.1/1.5):
::   - Binds ONLY to 127.0.0.1 (change via MCP_HTTP_BIND) + Host-Header guard.
::   - Optional: set MCP_HTTP_TOKEN -> Bearer auth is then required.
::   - Tiers: Read always on; Write via MCP_ALLOW_WRITE=1; Exec only stdio
::     (MCP_ALLOW_EXEC=1); query (Chat) opt-in via MCP_ALLOW_QUERY=1
::     (2026-08-31: query also works over HTTP when opted in).
cd /d "%~dp0"

set "AUTO_YES="
set "EXTRA_ARGS="
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="-y" (
    set "AUTO_YES=1"
    shift
    goto parse_args
)
if /i "%~1"=="--yes" (
    set "AUTO_YES=1"
    shift
    goto parse_args
)
REM no quotes around the whole assignment: they would end inside the argument
REM and leave an ^& or ^| in it unprotected
set EXTRA_ARGS=%EXTRA_ARGS% "%~1"
shift
goto parse_args
:args_done

echo.
echo  +=============================================================+
echo  ^|    HIVEMIND - MCP HTTP SERVER                               ^|
echo  ^|    AI tool server on 127.0.0.1:8090                         ^|
echo  +=============================================================+
echo.
echo  What this does:
echo    - Starts the HiveMind MCP server on http://127.0.0.1:8090.
echo    - Bound to localhost only, secured by the Host-Header guard.
echo    - Access tiers are controlled via the MCP_ALLOW_* environment
echo      variables described in the header comments above.
echo.

if not defined AUTO_YES (
    choice /c YN /n /m "Start the MCP server now? [Y/N] "
    if errorlevel 2 (
        echo.
        echo  Aborted - server not started.
        echo.
        exit /b 0
    )
    echo.
)
REM UV-CONSISTENCY (2026-09-09): use the project venv like every other
REM script - a bare `python` resolves to the system interpreter without the
REM installed dependencies.
set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY (
    py -3.14 --version >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%X in ('py -3.14 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%X"
    )
)
if not defined PY (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo  [ERROR] Python not found. Please run install.bat first.
    echo.
    if not defined HIVEMIND_NO_PAUSE (echo  Press any key to continue... & pause >nul)
    exit /b 1
)
if not defined MCP_HTTP_PORT set "MCP_HTTP_PORT=8090"
echo  [..] Starting MCP HTTP server on port %MCP_HTTP_PORT% (127.0.0.1)...
"%PY%" infra/mcp_server.py --http --port %MCP_HTTP_PORT% %EXTRA_ARGS%
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo  [ERROR] MCP server exited with an error. Read the message above.
    echo.
    if not defined HIVEMIND_NO_PAUSE (
        echo  Press any key to continue...
        pause >nul
    )
)
exit /b %RC%

