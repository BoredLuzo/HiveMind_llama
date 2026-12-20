@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "HM_PROFILE=%HIVEMIND_PROFILE%"
for %%A in (%*) do (
    if /i "%%~A"=="--autofit" set "HM_PROFILE=autofit"
    if /i "%%~A"=="--8gb" set "HM_PROFILE=8gb"
    if /i "%%~A"=="--reference-8gb" set "HM_PROFILE=8gb"
)

echo.
echo  +=============================================================+
echo  ^|    HIVEMIND - INSTALLATION ^(WINDOWS^)                        ^|
echo  ^|    Full setup: Python, packages, GPU backend                ^|
echo  +=============================================================+
echo.
echo  What this does (you will be asked before every step):
echo    [1/9] Python            - set up python environment
echo    [2/9] GPU backend       - CUDA (NVIDIA) or Vulkan (AMD/Intel)
echo    [3/9] llama.cpp backend - downloaded for the chosen backend
echo    [4/9] Windows tools     - optional POSIX tools (grep/sed/find)
echo    [5/9] Desktop shortcut  - optional, with the HiveMind icon
echo    [6/9] Models            - downloaded into your chosen folder
echo          (also offers optional Routing Decider and LSP packs;
echo           the judge role can use any installed model)
echo    [7/9] SearXNG           - optional web search (requires Docker)
echo    [8/9] Voice             - optional speech to text / text to speech
echo    [9/9] Telegram gateway  - optional: message HiveMind from
echo                              your phone via your own bot
echo                              (needs a @BotFather token, 2FA on)
echo.

echo   [Y] full install    [N] abort    [O] only the optional parts
echo       (Decider / LSP / SearXNG / Voice / Telegram - for an existing
echo        installation, or to add them to one you installed a while ago)
echo   [L] language servers only (LSP)
echo   [1-9] run only that single step (e.g. 6 = Models+Decider+LSP, 8 = Voice)
echo.
choice /c YNO123456789L /n /m "Install HiveMind now? [Y/N/O/L/1-9] "
set "SINGLE_STEP="
if errorlevel 13 goto lsp_only_entry
if errorlevel 12 (set "SINGLE_STEP=9" & goto single_step_dispatch)
if errorlevel 11 (set "SINGLE_STEP=8" & goto single_step_dispatch)
if errorlevel 10 (set "SINGLE_STEP=7" & goto single_step_dispatch)
if errorlevel 9  (set "SINGLE_STEP=6" & goto single_step_dispatch)
if errorlevel 8  (set "SINGLE_STEP=5" & goto single_step_dispatch)
if errorlevel 7  (set "SINGLE_STEP=4" & goto single_step_dispatch)
if errorlevel 6  (set "SINGLE_STEP=3" & goto single_step_dispatch)
if errorlevel 5  (set "SINGLE_STEP=2" & goto single_step_dispatch)
if errorlevel 4  (set "SINGLE_STEP=1" & goto single_step_dispatch)
if errorlevel 3 goto optionals_only
if errorlevel 2 (
    echo.
    echo  Aborted - nothing was installed.
    echo.
    exit /b 0
)
echo.
goto step_1

:step_1
REM ======================================================
REM [1/9] Python
REM ======================================================
echo  ==========================================================
echo   [1/9] Setting up Python
echo  ==========================================================
echo.

REM ======================================================
REM uv (fast Python package manager)
REM UV-ROBUST (2026-10-14): detection is existence-based over ALL known
REM install locations, and PATH changes are applied OUTSIDE parenthesized
REM blocks (batch expands %VARS% at parse time inside a block, so the old
REM in-block "set PATH + where uv" could never see a fresh install
REM (the ERROR-every-second-run report).
REM ======================================================
echo  ==========================================================
echo   [uv] Setting up package manager
echo  ==========================================================
echo.
set "UV_DIR="
where uv >nul 2>&1
if not errorlevel 1 set "UV_DIR=on_path"
if not defined UV_DIR if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_DIR=%USERPROFILE%\.local\bin"
if not defined UV_DIR if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "UV_DIR=%LOCALAPPDATA%\Microsoft\WinGet\Links"

if not defined UV_DIR (
    echo  [uv] uv not found - installing...
    echo  [uv] Target: %USERPROFILE%\.local\bin ^(added to PATH^)
    where winget >nul 2>&1
    if not errorlevel 1 (
        REM --source winget suppresses the MS store license agreement prompt
        winget install --id astral-sh.uv -e --source winget --silent --accept-package-agreements --accept-source-agreements
        if errorlevel 1 powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    ) else (
        powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    )
)

if not defined UV_DIR if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_DIR=%USERPROFILE%\.local\bin"
if not defined UV_DIR if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "UV_DIR=%LOCALAPPDATA%\Microsoft\WinGet\Links"
where uv >nul 2>&1
if not errorlevel 1 set "UV_DIR=on_path"

if not defined UV_DIR (
    echo.
    echo   [ERROR] uv could not be installed.
    echo   Install it manually: https://docs.astral.sh/uv/
    echo.
    echo  Press any key to continue... & pause >nul & exit /b 1
)
if not "%UV_DIR%"=="on_path" set "PATH=%PATH%;%UV_DIR%"
if not "%UV_DIR%"=="on_path" set "UV_PATH_ADDED=1"
echo   [uv] ok: %UV_DIR%
REM UV-NEW-SHELL (2026-10-17): this PATH fix lives in THIS process only. A
REM user who installed uv just now (winget / astral) has it in the registry
REM PATH, but any OTHER terminal that was already open - and the one they
REM open next from an old shortcut - may not see it yet, which is exactly the
REM "uv is installed but not in PATH" report. Say it instead of letting them
REM hit "uv is not recognized" later.
if not "%UV_DIR%"=="on_path" (
    echo   [uv] NOTE: uv was added to THIS window's PATH only.
    echo   [uv] NOTE: open a NEW terminal before running uv yourself
    echo   [uv] NOTE: ^(or log off/on^) so your shell sees the new PATH.
)
uv --version

SET "UV_NO_DEV=1"

REM PYTHON-VIA-UV (2026-09-09): provision the interpreter explicitly instead
REM of relying on a system Python. A fresh machine then needs NOTHING
REM preinstalled but this installer - uv downloads a managed CPython 3.14
REM (matching pyproject's requires-python) and `uv sync` uses it for the venv.
echo  ==========================================================
echo   [python] Ensuring Python 3.14 (managed by uv)
echo  ==========================================================
echo.
uv python install 3.14
if errorlevel 1 (
    REM A foreign python3.14.exe (e.g. a manual install in %USERPROFILE%\
    REM .local\bin) blocks uv from placing its managed copy. --force takes
    REM the name over; the interpreter version stays 3.14 either way.
    echo   [python] retrying with --force ^(an unmanaged python3.14.exe exists^)
    uv python install 3.14 --force
)
REM Hard gate: without a usable 3.14 the next step would silently pick
REM another interpreter (3.15 has no wheel for tree-sitter -> MSVC build
REM -> the install died here on a fresh machine, 2026-10-18).
uv python find 3.14 >nul 2>&1
if errorlevel 1 goto python_missing
REM UV-PATH-PERSIST (2026-11-05): uv puts the python3.14 shim in
REM %USERPROFILE%\.local\bin. If that directory is not in the user PATH yet,
REM add it once (idempotent) so a normal terminal can use uv/Python too.
if not exist "%USERPROFILE%\.local\bin" goto uv_path_done
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$d = Join-Path $env:USERPROFILE '.local\bin'; $p = [string][Environment]::GetEnvironmentVariable('Path','User'); if (($p -split ';') -contains $d) { 'present' } else { $new = (($p.TrimEnd(';')) + ';' + $d).TrimStart(';'); [Environment]::SetEnvironmentVariable('Path', $new, 'User'); 'added' }"`) do set "UV_PATH_STATE=%%P"
if /i "%UV_PATH_STATE%"=="added" echo   [uv] added %USERPROFILE%\.local\bin to the user PATH ^(new terminals only^).
:uv_path_done
echo.

REM ======================================================
REM Virtual environment (keeps the system Python clean)
REM ======================================================
echo  ==========================================================
echo   [venv] Setting up virtual environment
echo  ==========================================================
echo.
if not exist "%~dp0.venv" goto venv_ok
if exist "%~dp0.venv\Scripts\python.exe" goto venv_ok
echo   [venv] removing a broken leftover .venv (no python.exe inside)
rmdir /s /q "%~dp0.venv" >nul 2>&1
:venv_ok

REM SYNC-FLOW (2026-09-09): goto-based instead of parenthesized blocks - the
REM paths involved (%~dp0, %PY%) break cmd's block parser when the install
REM folder name contains parentheses (see PAREN-PATH-FIX below).
if exist "%~dp0pyproject.toml" goto uv_sync_project

REM RELEASE-FALLBACK: older release zips ship requirements.txt only (pre-uv
REM packaging). uv sync needs pyproject.toml and dies with "No pyproject.toml
REM found" - fall back to a plain venv + requirements install.
echo   [uv] pyproject.toml not found - using requirements.txt fallback.
uv venv --python 3.14
if errorlevel 1 goto uv_failed
uv pip install --python "%~dp0.venv\Scripts\python.exe" -r requirements.txt
if errorlevel 1 goto uv_failed
goto uv_done

:uv_sync_project
REM --frozen (2026-10-18): without a lockfile every install resolved the
REM newest package of the day - one machine got pydantic 2.14.1/2.50.1 and
REM another a different pair. uv.lock ships with the zip and pins all 64.
REM --inexact (2026-11-04): a re-run over an existing .venv must not remove
REM the optional decider/voice packages that are not part of the lock.
uv sync --all-extras --frozen --inexact --python 3.14
if errorlevel 1 goto uv_failed

:uv_done
goto venv_py_check

:python_missing
echo.
echo   [ERROR] No usable Python 3.14.
echo   uv could not provision it. Two ways out:
echo     1. Delete %USERPROFILE%\.local\bin\python3.14.exe (a foreign
echo        copy blocks uv) and run install.bat again.
echo     2. Install Python 3.14 from python.org, then run install.bat.
echo.
echo  Press any key to continue... & pause >nul & exit /b 1

:python_wrong_in_venv
echo.
echo   [ERROR] The virtual environment was built with the wrong Python:
for /f "usebackq delims=" %%V in (`"%~dp0.venv\Scripts\python.exe" -c "import sys;print(sys.version.split()[0])"`) do echo          found %%V
echo   HiveMind needs 3.14 (compiled dependencies only ship wheels up to
echo   that version). Fix: delete the .venv folder, then run install.bat
echo   again - it now pins the interpreter instead of taking the newest.
echo.
echo  Press any key to continue... & pause >nul & exit /b 1

:uv_failed
echo.
echo   [ERROR] Dependency installation failed (uv).
echo   Check your internet connection and run install.bat again.
echo.
echo  Press any key to continue... & pause >nul & exit /b 1

:venv_py_check
REM PYWIN32 (2026-10-18): the wheel registers itself through pywin32.pth +
REM pywin32_system32/ - no postinstall step is needed or shipped in a uv venv.
REM The venv must be 3.14. A silent fallback (3.15) breaks compiled
REM dependencies that only ship wheels up to 3.14.
"%~dp0.venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 14) else 1)" >nul 2>&1
if errorlevel 1 goto python_wrong_in_venv

REM ======================================================
REM [playwright] Chromium browser (for browser_tool)
REM ======================================================
echo  ==========================================================
echo   [playwright] Installing Chromium browser
echo  ==========================================================
echo.
REM The venv python is the deterministic context (uv run could resolve
REM elsewhere); on failure say the exact manual retry - a blocked Chromium
REM download is the usual cause
REM (proxy/firewall) and must not look like a broken install.
"%~dp0.venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 (
    echo.
    echo   [WARN] Chromium installation failed - HiveMind works without it,
    echo   only the browser tool stays unavailable. Usual cause: the
    echo   Chromium download was blocked ^(proxy/firewall^). Manual retry:
    echo     .venv\Scripts\python.exe -m playwright install chromium
    echo.
) else (
    echo   OK.
)
echo.

REM VENV-PY-FIX (2026-09-09): `uv python find` returns a managed/system
REM interpreter, NOT necessarily the project venv. The venv python is the
REM deterministic choice - it has the synced dependencies (httpx for
REM fetch_llamacpp.py, settings imports for the settings writer below).
set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" goto py_ok
echo.
echo   [ERROR] .venv not found after dependency install - install.bat cannot continue.
echo.
echo  Press any key to continue... & pause >nul & exit /b 1

:py_ok

echo   [OK] step 1/9 Python - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_2
REM ======================================================
REM [2/9] GPU backend (auto-detection)
REM ======================================================
echo  ==========================================================
echo   [2/9] GPU backend
echo  ==========================================================
echo.
echo   [V] Vulkan  - AMD / Intel GPUs
echo   [C] CUDA    - NVIDIA GPUs
echo.

REM Detect an NVIDIA GPU via nvidia-smi (name + driver CUDA version),
REM fall back to WMI (Win32_VideoAdapter) when nvidia-smi is unavailable.
set "HM_NVIDIA="
set "HM_GPU_NAME="
set "HM_DRIVER_CUDA="
nvidia-smi "--query-gpu=name" "--format=csv,noheader" >nul 2>&1
if not errorlevel 1 (
    for /f "usebackq delims=" %%G in (`nvidia-smi "--query-gpu=name" "--format=csv,noheader" 2^>nul ^| findstr /v /b /i "ERROR:"`) do if not defined HM_GPU_NAME set "HM_GPU_NAME=%%G"
    if defined HM_GPU_NAME (
        set "HM_NVIDIA=1"
        for /f "usebackq delims=" %%C in (`powershell -NoProfile -Command "& nvidia-smi 2>$null | ForEach-Object { if ($_ -match 'CUDA Version:\s*([\d.]+)') { $matches[1] } }"`) do set "HM_DRIVER_CUDA=%%C"
    )
)
if not defined HM_NVIDIA (
    for /f "usebackq delims=" %%G in (`powershell -NoProfile -Command "(Get-CimInstance Win32_VideoAdapter | Where-Object { $_.Name -match 'NVIDIA' } | Select-Object -First 1 -ExpandProperty Name)" 2^>nul`) do if not defined HM_GPU_NAME set "HM_GPU_NAME=%%G"
    if defined HM_GPU_NAME set "HM_NVIDIA=1"
)

if defined HM_NVIDIA (
    echo   Detected: !HM_GPU_NAME!
    if defined HM_DRIVER_CUDA echo   Driver CUDA version: !HM_DRIVER_CUDA!
    echo.
    echo   CUDA recommended for NVIDIA GPUs - the installer downloads the
    echo   llama.cpp build matching your driver's CUDA version automatically.
    echo.
    choice /c CVP /m "Choose backend ([C]UDA recommended / [V]ulkan / [P]ure CPU)"
    set "BACKEND=cuda"
    if errorlevel 3 (
        set "BACKEND=cpu"
    ) else if errorlevel 2 (
        set "BACKEND=vulkan"
    )
) else (
    echo   No NVIDIA GPU detected - Vulkan recommended for AMD/Intel.
    echo.
    choice /c VCP /m "Choose backend ([V]ulkan recommended / [C]uda / [P]ure CPU)"
    set "BACKEND=vulkan"
    if errorlevel 3 (
        set "BACKEND=cpu"
    ) else if errorlevel 2 (
        set "BACKEND=cuda"
    )
)
echo   Selected: %BACKEND%
echo.

REM VRAM budget: auto-detected (or preserved from settings.json on Repair).
REM Users can fine-tune VRAM budget visually in Quick Start Step 2 or the Models tab.
set "VRAM="
set "VRAM_FROM_SETTINGS="
for /f "usebackq delims=" %%V in (`powershell -NoProfile -Command "$s = if (Test-Path settings.json) { Get-Content settings.json -Raw | ConvertFrom-Json } else { $null }; Write-Output $s.vram_budget_gb"`) do set "VRAM=%%V"
if defined VRAM set "VRAM_FROM_SETTINGS=1"
if not defined VRAM if /i "%HM_PROFILE%"=="8gb" set "VRAM=7.5"
if not defined VRAM for /f "usebackq delims=" %%V in (`powershell -NoProfile -Command "& $env:PY -c 'from deploy.fetch_models import probe_hardware; v = probe_hardware()[0] or 0; print(v if v >= 2 else str())'" 2^>nul`) do set "VRAM=%%V"
if not defined VRAM set "VRAM=8.0"
set "VRAM_SRC=auto-detected"
if defined VRAM_FROM_SETTINGS set "VRAM_SRC=kept from settings.json"
echo   VRAM budget: %VRAM% GB ^(%VRAM_SRC%; adjustable in Quick Start / Models tab^)
echo.

REM Optional server port
set "HM_PORT="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$s = if (Test-Path settings.json) { Get-Content settings.json -Raw | ConvertFrom-Json } else { $null }; Write-Output $s.server_port"`) do set "HM_PORT=%%P"
if not defined HM_PORT set "HM_PORT=8001"
set "PORT_IN="
set /p "PORT_IN=Server port [Enter = keep %HM_PORT%]: "
set "PORT_OK="
if defined PORT_IN for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$p = $env:PORT_IN.Trim(); if ($p -match '^\d{1,5}$' -and [int]$p -ge 1 -and [int]$p -le 65535) { [int]$p }"`) do set "PORT_OK=%%P"
if defined PORT_OK set "HM_PORT=%PORT_OK%"
if defined PORT_IN if not defined PORT_OK echo   [WARN] That is not a port from 1 to 65535 - keeping %HM_PORT%.
echo.

REM SearXNG port: fixed default, only relevant if SearXNG is set up later -
REM not worth a prompt during install (PROMPT-DIET 2026-09-12).
set "SEARXNG_PORT=8888"

REM Write settings (gpu_backend + vram_budget_gb + server_port; workspace stays EMPTY).
REM Values are passed via environment variables instead of being embedded in
REM the Python code: otherwise cmd's %-signs clash with Python's %-operator.
set "HM_BACKEND=%BACKEND%"
set "HM_VRAM=%VRAM%"
REM INPUT-HARDENING (2026-11-04): a typo at the VRAM/port prompt used to
REM OVERWRITE the stored value with the default (port 0/99999 also passed the
REM old isdigit gate and broke the first server start). Garbage now keeps the
REM previous value; the port must be 1-65535.
"%PY%" -c "import os, re; from settings import load_settings, save_settings; s = load_settings(); vram_raw = os.environ.get('HM_VRAM', '8.0').strip().replace(',', '.'); _m = re.match(r'\d+(\.\d+)?', vram_raw); s['gpu_backend'] = os.environ.get('HM_BACKEND', 'vulkan'); _kv = s.get('vram_budget_gb', 8.0); s['vram_budget_gb'] = float(_m.group(0)) if _m else (_kv if isinstance(_kv, (int, float)) and _kv > 0 else 8.0); _p = os.environ.get('HM_PORT', '8001').strip(); _kp = s.get('server_port', 8001); s['server_port'] = int(_p) if _p.isdigit() and 1 <= int(_p) <= 65535 else (_kp if isinstance(_kp, int) and 1 <= _kp <= 65535 else 8001); s.setdefault('workspace', ''); save_settings(s); print('   settings.json written (gpu_backend={}, vram_budget_gb={}, server_port={})'.format(s['gpu_backend'], s['vram_budget_gb'], s['server_port']))"
if errorlevel 1 (
    echo.
    echo   [ERROR] Could not write settings.json.
    echo.
    echo  Press any key to continue... & pause >nul & exit /b 1
)
echo.

if /i "%HM_PROFILE%"=="reference" set "HM_PROFILE=8gb"
if /i "%HM_PROFILE%"=="reference-8gb" set "HM_PROFILE=8gb"
if not defined HM_PROFILE goto ask_hw_profile
if /i "%HM_PROFILE%"=="8gb" goto apply_hw_profile_8gb
if /i "%HM_PROFILE%"=="autofit" goto apply_hw_profile_autofit
:ask_hw_profile
echo   Settings profile for tuning parameters ^(ubatch, KV cache, concurrency^):
echo     [A] Auto-fit to your GPU/RAM ^(recommended for 12GB+ / 24GB / A100^)
echo     [8] Keep 8 GB reference defaults
choice /c A8 /n /m "Choose settings profile [A or 8]: "
if errorlevel 2 (
    set "HM_PROFILE=8gb"
    goto apply_hw_profile_8gb
)
set "HM_PROFILE=autofit"
:apply_hw_profile_autofit
if not exist deploy\hardware_autofit.py goto after_hw_profile
if defined VRAM_FROM_SETTINGS goto apply_hw_profile_autofit_keep_vram
"%PY%" deploy\hardware_autofit.py --profile autofit --backend "%HM_BACKEND%" --force
if errorlevel 1 echo   [WARN] Hardware auto-fit skipped - using default tuning parameters.
goto after_hw_profile
:apply_hw_profile_autofit_keep_vram
"%PY%" deploy\hardware_autofit.py --profile autofit --backend "%HM_BACKEND%" --vram-gb "%HM_VRAM%" --keep-vram-budget --force
if errorlevel 1 echo   [WARN] Hardware auto-fit skipped - using default tuning parameters.
goto after_hw_profile
:apply_hw_profile_8gb
if not exist deploy\hardware_autofit.py goto after_hw_profile
"%PY%" deploy\hardware_autofit.py --profile 8gb --backend "%HM_BACKEND%" --force
if errorlevel 1 echo   [WARN] Reference 8 GB profile skipped - using default tuning parameters.
:after_hw_profile
echo.

echo   [OK] step 2/9 GPU backend - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_3
REM ======================================================
REM [3/9] llama.cpp backend
REM ======================================================
echo  ==========================================================
echo   [3/9] llama.cpp backend
echo  ==========================================================
echo.
echo   Target: %~dp0llama\
echo.
choice /c YN /n /m "Download llama.cpp backend now? [Y/N] "
if errorlevel 2 goto llama_check
"%PY%" deploy\fetch_llamacpp.py --backend %BACKEND% --upgrade
REM PAREN-IF-FIX (2026-09-01): the old `if errorlevel 1 ( ... )` block put the
REM bare %~dp0llama path INSIDE a parenthesized block. With an install folder
REM like "...\HiveMind_v1.0.3 (4)\" the ')' from the path closed the block early
REM and cmd aborted the batch silently right after a successful llama download.
REM `goto` skips the error lines without a parenthesized block.
if not errorlevel 1 goto llama_check
echo.
echo   [ERROR] Could not download llama.cpp automatically.
echo   Download it manually from https://github.com/ggml-org/llama.cpp/releases
echo   and extract it into %~dp0llama\, then run install.bat again.
echo.
echo   Stopping BEFORE the model download - prevents ~30 GB wasted downloads.
echo.
echo  Press any key to continue... & pause >nul & exit /b 1
:llama_check
set "HAVE_LLAMA="
REM PAREN-PATH-FIX (2026-09-01): a `for /f` over "%~dp0..." breaks when the
REM install folder contains parentheses (e.g. "...\HiveMind_v1.0.3 (3)\") -
REM cmd eats the ')' as the end of the for-block and the batch dies silently.
REM The path is passed to PowerShell via an ENV var so the parens never go
REM through cmd's for-block parser.
set "HM_LLAMA_ROOT=%~dp0llama"
for /f "usebackq delims=" %%F in (`powershell -NoProfile -Command "$r = $env:HM_LLAMA_ROOT; if (Get-ChildItem -Recurse -Path $r -Filter llama-server.exe -ErrorAction SilentlyContinue) { '1' }"`) do set "HAVE_LLAMA=%%F"
if defined HAVE_LLAMA (
    echo   [OK] llama-server.exe found.
) else (
    echo   [NOTE] No llama-server.exe found.
    echo   HiveMind will only start once llama.cpp is present -
    echo   but you can already download the models now.
)
echo.

echo   [OK] step 3/9 llama.cpp backend - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_4
REM ======================================================
REM [4/9] Windows tools (optional: POSIX tools for the agent)
REM Models are trained on GNU coreutils and write grep/sed/awk/find.
REM Microsoft Core Utils are the official port. Optional, never fatal:
REM without them the coder prompt points at the built-in tools.
REM ======================================================
echo  ==========================================================
echo   [4/9] Windows tools (optional)
echo  ==========================================================
echo.
echo   Coding models are trained on Linux and write things like
echo     grep -rn "foo" src/
echo     head -50 build.log
echo   On Windows those commands do not exist. Microsoft Core Utils
echo   are the official port and make them work.
echo.
set "HAVE_COREUTILS="
where grep >nul 2>&1
if not errorlevel 1 set "HAVE_COREUTILS=1"
if not defined HAVE_COREUTILS if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\grep.exe" set "HAVE_COREUTILS=1"
if not defined HAVE_COREUTILS goto coreutils_ask
echo   [OK] POSIX tools are already available - nothing to do.
goto coreutils_done
:coreutils_ask
REM run_bash uses Git Bash when it is installed (run_bash_shell=auto) and Git
REM ships grep/sed/awk/find in usr\bin. CoreUtils only matters for the
REM PowerShell fallback, so an install with Git Bash does not need the prompt.
set "HAVE_GITBASH="
if exist "%ProgramFiles%\Git\usr\bin\grep.exe" set "HAVE_GITBASH=1"
if not defined HAVE_GITBASH if exist "%ProgramFiles(x86)%\Git\usr\bin\grep.exe" set "HAVE_GITBASH=1"
if not defined HAVE_GITBASH goto coreutils_winget
echo   [OK] Git Bash is installed - run_bash uses it and it already ships
echo        grep/sed/awk/find. No Core Utils needed (only a PowerShell-only
echo        setup would want them).
goto coreutils_done
:coreutils_winget
set "HAVE_WINGET="
where winget >nul 2>&1
if not errorlevel 1 set "HAVE_WINGET=1"
if not defined HAVE_WINGET goto coreutils_nowinget
echo   Install Microsoft Core Utils now (~5 MB, from the Microsoft Store)?
choice /c YN /n /m "Install Core Utils? [Y/N] "
if errorlevel 2 goto coreutils_skipped
echo.
winget install --id Microsoft.CoreUtils -e --silent --accept-package-agreements --accept-source-agreements
if not errorlevel 1 goto coreutils_verify
REM The package id is not in every winget source snapshot. The Store product
REM id is the documented route and resolves through the msstore source.
echo   [INFO] The winget id did not resolve - trying the Store product id...
winget install --source msstore --id 9NBLGGH4R32N --silent --accept-package-agreements --accept-source-agreements
:coreutils_verify
REM Verify by package, not only by PATH: when the Store package is already
REM installed, the App Execution Alias is not yet on the PATH of the running
REM cmd, and a PATH-only gate would report a finished install as failed.
where grep >nul 2>&1
if not errorlevel 1 goto coreutils_ok
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\grep.exe" goto coreutils_ok_alias
powershell -NoProfile -Command "if (Get-AppxPackage -Name Microsoft.Coreutils) { exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 goto coreutils_ok_alias
goto coreutils_failed
:coreutils_ok_alias
echo.
echo   [OK] Core Utils are installed. Windows exposes grep/sed/awk/find as
echo        app aliases in %LOCALAPPDATA%\Microsoft\WindowsApps - a shell that
echo        was already open does not see them yet. HiveMind picks them up on
echo        its next start (or after a fresh login).
goto coreutils_done
:coreutils_ok
echo.
echo   [OK] Core Utils installed. The agent can use grep/sed/awk/find now.
goto coreutils_done
:coreutils_failed
echo.
echo   [NOTE] The install did not complete. Nothing is broken:
echo   HiveMind tells the coder to use its own tools instead.
echo   Retry later with:  winget install --source msstore --id 9NBLGGH4R32N
echo   Or install "Coreutils for Windows" from the Microsoft Store.
goto coreutils_done
:coreutils_nowinget
echo   [NOTE] winget is not available, so Core Utils cannot be installed
echo   automatically. HiveMind works without them.
echo   Manual: https://learn.microsoft.com/en-us/windows/core-utils/overview
goto coreutils_done
:coreutils_skipped
echo   Skipped - add it later with: winget install --source msstore --id 9NBLGGH4R32N
:coreutils_done
echo.

REM [5/9] Desktop shortcut (optional, HiveMind icon)
REM SHORTCUT-FIRST (2026-09-12): asked BEFORE the long network steps,
REM so a fresh install always gets the icon even if the user aborts
REM during model downloads.
REM ======================================================
echo   [OK] step 4/9 Windows tools - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_5
echo  ==========================================================
echo   [5/9] Desktop shortcut
echo  ==========================================================
echo.
echo   Creates "HiveMind.lnk" on the Desktop that starts
echo   start_hivemind.bat with the HiveMind icon.
echo.
choice /c YN /n /m "Create a Desktop shortcut with the HiveMind icon? [Y/N] "
if errorlevel 2 goto shortcut_done
set "HIVEMIND_NO_PAUSE=1"
call "%~dp0create_shortcut.bat"
set "HIVEMIND_NO_PAUSE="
:shortcut_done
echo.

echo   [OK] step 5/9 Desktop shortcut - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_6
REM ======================================================
REM [6/9] Models
REM ======================================================
echo  ==========================================================
echo   [6/9] Models
echo  ==========================================================
echo.
REM SKIP-PROMPT (2026-10-16): every optional step asks first - Models was
REM the only one that dropped you straight into the menu.
choice /c YN /n /m "Set up / register models now? [Y/N] "
if errorlevel 2 (
    echo   Skipped - run setup_models.bat anytime.
    goto decider_model_step
)
REM No folder prompt here - setup_models.bat asks ONCE (download target;
REM existing GGUFs in that folder get registered automatically).
set "HIVEMIND_NO_PAUSE=1"
call "%~dp0setup_models.bat"
set "HIVEMIND_NO_PAUSE="

REM [6b] Routing decider (OPTIONAL, opt-in) ----------------------------------
REM OPT-IN (2026-10-16, clarified 2026-10-28; auto 2026-12-12): the decider
REM runs in Auto mode only when installed (`routing_decider: "auto"`). It is a small GLiNER2 encoder on the CPU that
REM picks direct answer vs. code run before a model starts. Pre-warming here
REM only saves the download later; the engine can also fetch it on first use.
REM Enter = skip. A failure here never aborts the install.
:decider_model_step
echo.
echo   Routing decider (optional): a small CPU classifier that picks
echo   direct answer vs. code run in Auto mode. It needs gliner2 + CPU torch
echo   (~2.5 GB env) plus the model (~1-2 GB). When installed, Auto uses it
echo   by itself. Without it, keyword rules decide.
REM REPAIR: a kept decider model means it was installed before - reinstall
REM the package without a question (a rebuilt .venv loses it).
set "DEC_HAD="
for %%F in ("%~dp0models\decider\gliner25-decide\*") do if exist "%%~F" set "DEC_HAD=1"
if defined DEC_HAD echo   Installed before - checking and repairing it now.
if defined DEC_HAD goto decider_install
choice /c YN /n /t 30 /d N /m "Install the decider environment + model? [y/N] "
if errorlevel 2 (
    echo   Skipped. Add it later: deploy\check_optionals.bat
    goto lsp_step
)
:decider_install
REM DECIDER-ENV (2026-10-21, audit): the model weights alone are useless
REM without the gliner2 package and CPU torch - the first version of this
REM step downloaded only the weights and the decider still fell back to
REM rules. CPU wheel index keeps torch lean (~200 MB instead of the CUDA
REM monolith); failures degrade gracefully (rules fallback at runtime).
REM
REM Every command here writes to logs\decider_install.log as well: a step that
REM downloads ~2.5 GB can fail in ways the console scrolls past, and without
REM the log there is nothing to diagnose afterwards.
if not exist "logs" mkdir "logs" 2>nul
set "DEC_LOG=logs\decider_install.log"
echo  Working - the environment download can take a few minutes...
echo  Log: %DEC_LOG%
echo. >> "%DEC_LOG%"
echo ==== %DATE% %TIME% ==== >> "%DEC_LOG%"
REM UV-ONLY (2026-11-04): installer and updater both install optional Python
REM packages through uv. The installer has already provisioned uv above;
REM falling back to a pip that may not exist in the uv venv only hid errors.
uv pip install --python "%PY%" --index-url https://download.pytorch.org/whl/cpu torch --quiet >> "%DEC_LOG%" 2>&1
if errorlevel 1 uv pip install --python "%PY%" torch --quiet >> "%DEC_LOG%" 2>&1
uv pip install --python "%PY%" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt --quiet >> "%DEC_LOG%" 2>&1
if errorlevel 1 uv pip install --python "%PY%" gliner2[local] transformers huggingface_hub --quiet >> "%DEC_LOG%" 2>&1
echo  Fetching the model weights...
"%PY%" -c "from huggingface_hub import snapshot_download; snapshot_download('fastino/GLiNER2.5-Decide')" >> "%DEC_LOG%" 2>&1
set "DEC_SNAP=%errorlevel%"
"%PY%" -c "import torch, gliner2; from gliner2 import AutoExtractor" >nul 2>&1
REM INSTALLER-AUDIT (2026-11-01): the "ready" message used to key only on
REM the snapshot exit - huggingface_hub succeeds even when torch/gliner2
REM failed, and offline it is the snapshot that fails. Gate on BOTH.
if errorlevel 1 (
    echo   [NOTE] Environment incomplete ^(torch/gliner2 import failed^).
    echo          Keyword rules decide; re-run this step to retry.
    echo          Details: %DEC_LOG%
) else if not "%DEC_SNAP%"=="0" (
    echo   [NOTE] Model download failed ^(offline?^) - environment is ready,
    echo          the engine fetches the model on first use when online.
    echo          Details: %DEC_LOG%
) else (
    echo   Decider environment + model ready - enabling it later is instant.
)
goto lsp_step

:lsp_only_entry
echo.
echo   Running language-server setup only [L] ...
echo.
call :init_resume_env
set "SINGLE_STEP=L"
goto lsp_step_pick

:lsp_step
REM [6c] Language servers (optional) -----------------------------------------
REM Verified packs only; the installer script lists what is not offered (Go,
REM Lua) and why. Skipped silently when the user says no.
echo.
echo   Language servers (optional): gives the coding agent real diagnostics,
echo   definition/reference lookup and formatting for the languages you use.
echo   Nothing is required - the built-in analysis works without them.
choice /c YN /n /m "Install language-server packs now? [Y/N] "
if errorlevel 2 (
    echo   Skipped. Add later: deploy\install_lsp_packs.bat
    goto lsp_done
)
:lsp_step_pick
echo.
REM no `call` here would end this installer when the list script returns.
call deploy\install_lsp_packs.bat --list
echo.
set "LSP_PICK="
set /p "LSP_PICK=Pack numbers (e.g. 1,2,3 or A = all - Enter = skip): "
if not defined LSP_PICK goto lsp_done
REM the script takes space-separated numbers; commas are what people type
set "LSP_PICK=%LSP_PICK:,= %"
call "%~dp0deploy\install_lsp_packs.bat" %LSP_PICK%

:lsp_done
echo   [OK] step 6/9 Models - done.
echo.
if defined SINGLE_STEP goto install_summary
:searxng_step
REM [7/9] SearXNG (optional)
REM ======================================================
echo.
echo  ==========================================================
echo   [7/9] SearXNG (web search, requires Docker Desktop)
echo  ==========================================================
echo.
where docker >nul 2>&1
if errorlevel 1 (
    echo   Docker not found - web search stays disabled.
    echo   Can be installed later: searxng.bat
    echo.
) else (
    choice /c YN /n /m "Set up SearXNG now? [Y/N] "
    if !errorlevel! equ 1 call "%~dp0searxng.bat" install %SEARXNG_PORT%
)

echo.

echo   [OK] step 7/9 SearXNG - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_8
echo  ==========================================================
echo   [8/9] Voice (optional: speech to text / text to speech)
echo  ==========================================================
echo.
echo   Local speech-to-text turns a Telegram voice note (or the
echo   UI microphone) into text. Nothing is installed by default;
echo   the engine + model are ~420 MB and CPU only (English only).
echo.
echo   This step is OPTIONAL and can be run at any time later -
echo   NO reinstall needed, nothing else in the install changes:
echo     - Settings -^> Voice -^> Download  (UI, with progress)
echo     - or deploy\setup_voice.bat [model] [--tts^|--woof^|--both]
echo   Text-to-speech supports two local engines:
echo     - Underdog Woof (recommended): CPU NumPy ~41 MB, no Hugging Face login needed
echo     - Pocket TTS: PyTorch CPU ~200 MB, gated Hugging Face model
echo       (accept kyutai/pocket-tts + Read token + hf auth login once)
echo.
echo   [1] Speech to text only              (~420 MB, English)
echo   [2] Speech to text + text to speech  (STT + pick Underdog Woof or Pocket TTS)
echo   [3] Text to speech only              (pick Underdog Woof or Pocket TTS)
echo   [4] Skip (recommended if unsure) - add it later without reinstalling:
echo       Settings -^> Voice, or deploy\setup_voice.bat
echo.
set "VOICE_PICK="
set /p VOICE_PICK=Choose [1-4, default 4]: 
if not defined VOICE_PICK set "VOICE_PICK=4"
REM INPUT-HARDENING (2026-11-04): anything that is not 1-4 used to fall
REM through SILENTLY (no message, no setup). Normalize it to the skip choice
REM so the user at least sees the "Skipped" hint.
if not "%VOICE_PICK%"=="1" if not "%VOICE_PICK%"=="2" if not "%VOICE_PICK%"=="3" if not "%VOICE_PICK%"=="4" set "VOICE_PICK=4"
if "%VOICE_PICK%"=="4" goto voice_skip
if "%VOICE_PICK%"=="1" goto voice_stt_only
echo.
echo   Text-to-speech provider:
echo     [W] Underdog Woof  (recommended - CPU NumPy ~41 MB, no Hugging Face login needed)
echo     [P] Pocket TTS     (PyTorch CPU ~200 MB, gated Hugging Face model)
echo     [B] Both           (install Underdog Woof + Pocket TTS)
echo.
set "TTS_PICK="
set /p "TTS_PICK=TTS provider [W/P/B, default W]: "
if /i "%TTS_PICK%"=="B" goto voice_both_tts
if /i "%TTS_PICK%"=="P" goto voice_pocket_tts
set "TTS_FLAGS=--woof"
set "TTS_PREF=woof"
if "%VOICE_PICK%"=="2" set "TTS_FLAGS=parakeet-q4k --woof"
goto voice_run_tts
:voice_pocket_tts
set "TTS_FLAGS=--tts"
set "TTS_PREF=pocket"
if "%VOICE_PICK%"=="2" set "TTS_FLAGS=--both"
goto voice_run_tts
:voice_both_tts
set "TTS_FLAGS=--tts --woof"
set "TTS_PREF=woof"
if "%VOICE_PICK%"=="2" set "TTS_FLAGS=--both --woof"
:voice_run_tts
REM The voice script pauses for a key on its own; inside the installer that
REM looks like a freeze right before step [9/9]. It honours this flag.
set "HIVEMIND_NO_PAUSE=1"
call "%~dp0deploy\setup_voice.bat" %TTS_FLAGS%
set "HIVEMIND_NO_PAUSE="
if not defined PY goto voice_done
if not exist "%PY%" goto voice_done
set "HM_TTS_PREF=%TTS_PREF%"
"%PY%" -c "import os; from settings import load_settings, save_settings; s = load_settings(); s['tts_backend'] = os.environ.get('HM_TTS_PREF', 'pocket'); save_settings(s)" >nul 2>&1
goto voice_done
:voice_stt_only
set "HIVEMIND_NO_PAUSE=1"
call "%~dp0deploy\setup_voice.bat"
set "HIVEMIND_NO_PAUSE="
goto voice_done
:voice_skip
echo   Skipped - add it later with no reinstall: Settings -^> Voice, or deploy\setup_voice.bat.
:voice_done
echo.

echo   [OK] step 8/9 Voice - done.
echo.
if defined SINGLE_STEP goto install_summary
:step_9
echo  ==========================================================
echo   [9/9] Telegram gateway (optional)
echo  ==========================================================
echo.
echo   Control HiveMind from your phone via your own Telegram bot.
echo   You need a bot token from @BotFather in Telegram (2-3 min)
echo   and two-step verification ON for your Telegram account.
echo   The gateway is OFF until you set it up - skipping is fine
echo   (set it up anytime: start_gateway.bat setup).
echo.
choice /c YN /n /m "Set up the Telegram gateway now? [Y/N] "
if errorlevel 2 goto tg_done
set "HIVEMIND_NO_PAUSE=1"
call "%~dp0start_gateway.bat" setup
set "HIVEMIND_NO_PAUSE="
:tg_done
echo.

echo   [OK] step 9/9 Telegram gateway - done.
echo.
:install_summary
if not defined HM_PORT set "HM_PORT=8001"
echo  ==============================================================
echo   Installation finished^^!
echo.
echo   Start:        start_hivemind.bat
echo   UI:           http://localhost:%HM_PORT%
echo   Optional:     Telegram gateway - start_gateway.bat setup
echo                 (docs\gateway_setup.md, off by default)
echo   Optional:     Voice - deploy\setup_voice.bat [--tts^|--woof^|--both]
echo                 (no reinstall needed, or use Settings -^> Voice)
echo.
echo   IMPORTANT: Before the first run, set a workspace
echo   in the UI (field "Workspace") - there is no default.
if defined UV_PATH_ADDED (
echo.
echo   NOTE: uv was installed into %UV_DIR% and that folder was added to
echo   NOTE: your PATH. If you want to run "uv" yourself in a terminal,
echo   NOTE: open a NEW terminal first ^(this window has the PATH, others
echo   NOTE: opened before the install may not see it.
)
echo  ==============================================================
echo.
echo  Press any key to continue...
pause >nul
exit /b 0

REM ======================================================
REM  OPTIONALS ONLY -- reached with [O] at the first prompt.
REM  Runs Decider, LSP, SearXNG, Voice and Telegram gateway.
REM  Written with labels instead of if-blocks on purpose -
REM  parenthesised blocks choke on text that contains ")".
REM ======================================================
:optionals_only
echo.
echo  ==========================================================
echo   Optional parts only
echo  ==========================================================
echo.
echo   Skipping: Python, GPU backend, llama.cpp, Windows tools, shortcut, model weights.
echo   Running : Routing decider, Language servers (LSP), SearXNG, Voice, Telegram gateway.
echo.

call :init_resume_env

if defined PY goto opt_have_venv
echo   [NOTE] No Python environment in this folder. SearXNG works on its own,
echo          but Decider, Voice and the Telegram gateway need the full install
echo          first (step 1/9). Everything below will tell you if it is missing.
echo.
:opt_have_venv

goto decider_model_step

:single_step_dispatch
echo.
echo   Running single step [%SINGLE_STEP%/9] ...
echo.
call :init_resume_env
if "%SINGLE_STEP%"=="1" goto step_1
if not defined PY echo   [NOTE] No .venv Python found yet - run step 1 first if this step needs Python.
if not defined PY echo.
if "%SINGLE_STEP%"=="2" goto step_2
if "%SINGLE_STEP%"=="3" goto step_3
if "%SINGLE_STEP%"=="4" goto step_4
if "%SINGLE_STEP%"=="5" goto step_5
if "%SINGLE_STEP%"=="6" goto step_6
if "%SINGLE_STEP%"=="7" goto searxng_step
if "%SINGLE_STEP%"=="8" goto step_8
if "%SINGLE_STEP%"=="9" goto step_9
goto install_summary

:init_resume_env
REM uv may be missing from the PATH of an older terminal; the single steps need it.
where uv >nul 2>&1
if not errorlevel 1 goto resume_uv_ok
if exist "%USERPROFILE%\.local\bin\uv.exe" set "PATH=%PATH%;%USERPROFILE%\.local\bin"
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"
:resume_uv_ok
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined BACKEND (
    set "BACKEND=vulkan"
    if exist "settings.json" (
        for /f "usebackq delims=" %%B in (`powershell -NoProfile -Command "$s = if (Test-Path settings.json) { Get-Content settings.json -Raw | ConvertFrom-Json } else { $null }; if ($s.gpu_backend) { $s.gpu_backend }"`) do set "BACKEND=%%B"
    )
)
if not defined SEARXNG_PORT set "SEARXNG_PORT=8888"
if not defined HM_PORT (
    set "HM_PORT="
    for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$s = if (Test-Path settings.json) { Get-Content settings.json -Raw | ConvertFrom-Json } else { $null }; Write-Output $s.server_port"`) do set "HM_PORT=%%P"
    if not defined HM_PORT set "HM_PORT=8001"
)
goto :eof
