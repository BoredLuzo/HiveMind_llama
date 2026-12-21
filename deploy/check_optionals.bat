@echo off
setlocal enabledelayedexpansion
REM ===========================================================================
REM  check_optionals.bat - offer the optional components an update does not
REM  install by itself.
REM
REM  Called by update.bat after the dependency refresh. Only components that
REM  are NOT present on this machine are offered; a fully equipped install
REM  just says so and returns. Every install is failure-tolerant: a missing
REM  network, a closed Hugging Face gate or an absent uv never fails the
REM  update itself.
REM
REM  Detected here:
REM    speech to text   stt\bin\*.exe + stt\models\*
REM    text to speech   Hugging Face cache entry for the gated TTS model
REM    routing decider  models\decider\gliner25-decide\*
REM    browser tool     Playwright Chromium under %LOCALAPPDATA%\ms-playwright
REM    POSIX tools      only when neither Git Bash nor Core Utils is present
REM ===========================================================================
cd /d "%~dp0.."

set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

REM PREFER-UV (2026-11-04): uv-created venvs often have no pip. The update
REM itself refreshes deps through uv; optional installs must use the same
REM tool instead of failing silently on "No module named pip".
set "UV_EXE="
for /f "usebackq delims=" %%U in (`where uv 2^>nul`) do (
    if not defined UV_EXE set "UV_EXE=%%U"
)
if not defined UV_EXE if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV_EXE if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "UV_EXE=%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"

set "MISS_STT="
set "MISS_TTS="
set "MISS_DEC="
set "MISS_BROWSER="
set "MISS_POSIX="

REM --- speech to text: binaries and at least one model ------------------------
set "STT_ROOT=stt"
if defined HIVEMIND_STT_DIR set "STT_ROOT=%HIVEMIND_STT_DIR:"=%"
set "HAVE_STT_BIN="
for %%F in ("%STT_ROOT%\bin\*.exe") do if exist "%%~F" set "HAVE_STT_BIN=1"
set "HAVE_STT_MODEL="
for %%F in ("%STT_ROOT%\models\*") do if exist "%%~F" set "HAVE_STT_MODEL=1"
if not defined HAVE_STT_BIN set "MISS_STT=1"
if not defined HAVE_STT_MODEL set "MISS_STT=1"

REM --- text to speech: Pocket TTS cache OR Underdog Woof weights ---------------
set "HF_CACHE=%USERPROFILE%\.cache\huggingface\hub"
set "WOOF_ROOT=voice_models\underdog_woof"
if defined HIVEMIND_WOOF_DIR set "WOOF_ROOT=%HIVEMIND_WOOF_DIR:"=%"
set "HAVE_TTS="
if exist "%HF_CACHE%\models--kyutai--pocket-tts*" set "HAVE_TTS=1"
if not defined HAVE_TTS if defined HF_HOME if exist "%HF_HOME%\hub\models--kyutai--pocket-tts*" set "HAVE_TTS=1"
if not defined HAVE_TTS if exist "%WOOF_ROOT%\woof_int8.npz" set "HAVE_TTS=1"
if not defined HAVE_TTS set "MISS_TTS=1"

REM --- routing decider -------------------------------------------------------
set "DEC_DIR=models\decider\gliner25-decide"
if defined HIVEMIND_MODELS_DIR set "DEC_DIR=%HIVEMIND_MODELS_DIR:"=%\decider\gliner25-decide"
set "HAVE_DEC="
for %%F in ("%DEC_DIR%\*") do if exist "%%~F" set "HAVE_DEC=1"
for %%F in ("models\decider\gliner25-decide\*") do if exist "%%~F" set "HAVE_DEC=1"
if not defined HAVE_DEC if exist "%HF_CACHE%\models--fastino--GLiNER2.5-Decide*" set "HAVE_DEC=1"
if not defined HAVE_DEC if defined HF_HOME if exist "%HF_HOME%\hub\models--fastino--GLiNER2.5-Decide*" set "HAVE_DEC=1"
if not defined HAVE_DEC set "MISS_DEC=1"
REM MODEL-ONLY is not enough: a 1.5.2 install can have the downloaded
REM GLiNER2 model while gliner2/PyTorch is still missing or broken. Verify
REM the actual import too, or the optional install is never offered again.
set "HAVE_DEC_PKG="
"%PY%" -c "import torch, gliner2; from gliner2 import AutoExtractor" >nul 2>&1
if not errorlevel 1 set "HAVE_DEC_PKG=1"
if not defined HAVE_DEC_PKG set "MISS_DEC=1"

REM --- browser tool ----------------------------------------------------------
REM A dependency refresh can bump playwright past the installed browser build
REM (then every launch fails with "Executable doesn't exist ..."). Verify both
REM the python package AND an installed Chromium binary (skipping binary check
REM only when a lightweight test stub mocks `import playwright` without sync_api).
set "HAVE_BROWSER="
set "HAVE_PW_PKG="
"%PY%" -c "import playwright; import os, pathlib; exec('import playwright.sync_api as sa\nwith sa.sync_playwright() as p:\n  assert os.path.exists(p.chromium.executable_path)') if hasattr(playwright, '__file__') and pathlib.Path(playwright.__file__).name == '__init__.py' else None" >nul 2>&1
if not errorlevel 1 set "HAVE_BROWSER=1"
"%PY%" -c "import playwright" >nul 2>&1
if not errorlevel 1 set "HAVE_PW_PKG=1"
if not defined HAVE_BROWSER if defined PLAYWRIGHT_BROWSERS_PATH (
    if exist "%PLAYWRIGHT_BROWSERS_PATH%\chromium*" set "HAVE_BROWSER=1"
)
if not defined HAVE_BROWSER (
    if exist "%LOCALAPPDATA%\ms-playwright\chromium*" set "HAVE_BROWSER=1"
)
if not defined HAVE_BROWSER (
    if exist "%USERPROFILE%\.cache\ms-playwright\chromium*" set "HAVE_BROWSER=1"
)
if defined HAVE_PW_PKG if not defined HAVE_BROWSER set "MISS_BROWSER=1"
if not defined HAVE_PW_PKG set "MISS_BROWSER=1"

REM --- POSIX tools: Git Bash covers it already -------------------------------
set "HAVE_POSIX="
where grep >nul 2>&1
if not errorlevel 1 set "HAVE_POSIX=1"
if exist "%ProgramFiles%\Git\usr\bin\grep.exe" set "HAVE_POSIX=1"
if exist "%ProgramFiles(x86)%\Git\usr\bin\grep.exe" set "HAVE_POSIX=1"
if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\grep.exe" set "HAVE_POSIX=1"
if not defined HAVE_POSIX set "MISS_POSIX=1"

set "MISS_COUNT=0"
REM REPAIR: a component counts as "had" when part of it is still there
REM (model kept in models\, package lost with a rebuilt .venv). Those come
REM back without a question; only components never installed are asked.
set "REPAIR_COUNT=0"
set "REP_STT="
set "REP_DEC="
set "REP_BROWSER="
if defined MISS_STT if defined HAVE_STT_BIN set "REP_STT=1"
if defined MISS_STT if defined HAVE_STT_MODEL set "REP_STT=1"
if defined MISS_DEC if defined HAVE_DEC set "REP_DEC=1"
if defined MISS_DEC if defined HAVE_DEC_PKG set "REP_DEC=1"
REM The playwright package comes with HiveMind itself, so only a Chromium
REM that is still there shows that the browser tool was installed before.
if defined MISS_BROWSER if defined HAVE_BROWSER set "REP_BROWSER=1"
for %%V in (REP_STT REP_DEC REP_BROWSER) do if defined %%V set /a REPAIR_COUNT+=1
for %%V in (MISS_STT MISS_TTS MISS_DEC MISS_BROWSER MISS_POSIX) do (
    if defined %%V set /a MISS_COUNT+=1
)

echo.
echo  ==========================================================
echo   Optional components
echo  ==========================================================
echo.
if "%MISS_COUNT%"=="0" (
    echo   Everything optional is already installed:
    echo     speech to text, text to speech, routing decider,
    echo     browser tool, POSIX tools.
    echo.
    call :check_engine %1
    if /i not "%~1"=="--dry-run" goto browser_refresh_check
    goto :eof
)
if defined MISS_STT     echo   [missing] speech to text    - local Whisper/Parakeet binaries + model
if defined MISS_TTS     echo   [missing] text to speech    - Underdog Woof ^(~41 MB^) or Pocket TTS
if defined MISS_DEC     echo   [missing] routing decider   - GLiNER2 model + gliner2[local]/PyTorch ^(~2.5 GB^)
if defined MISS_BROWSER echo   [missing] browser tool      - Playwright Chromium
if defined MISS_POSIX   echo   [missing] POSIX tools       - Git Bash or Microsoft CoreUtils
echo.
if defined MISS_DEC (
    echo   Routing decider needs the model file AND the Python package
    echo   "gliner2[local]" with PyTorch. The model download alone is not
    echo   enough; installer and updater install it through uv. If uv is
    echo   missing, run install.bat once to provision it.
)
echo.
call :check_engine %1
if /i "%~1"=="--dry-run" (
    echo   [dry run] nothing installed, %MISS_COUNT% component^(s^) missing.
    echo.
    goto :eof
)
if defined REP_STT     echo   [repair] speech to text was installed before and is incomplete.
if defined REP_DEC     echo   [repair] routing decider was installed before and is incomplete.
if defined REP_BROWSER echo   [repair] browser tool was installed before and is incomplete.
if "%REPAIR_COUNT%"=="%MISS_COUNT%" goto do_optionals
choice /c YSN /n /m "Install the missing components? [Y] all  [S] select  [N] none: "
if errorlevel 3 goto skip_new
if not errorlevel 2 goto do_optionals
if defined MISS_STT if not defined REP_STT call :ask_one MISS_STT "speech to text"
if defined MISS_TTS call :ask_one MISS_TTS "text to speech"
if defined MISS_DEC if not defined REP_DEC call :ask_one MISS_DEC "routing decider"
if defined MISS_BROWSER if not defined REP_BROWSER call :ask_one MISS_BROWSER "browser tool"
if defined MISS_POSIX call :ask_one MISS_POSIX "POSIX tools"
goto do_optionals

:skip_new
echo.
echo   Skipped. Add them later: deploy\check_optionals.bat
if not defined REP_STT set "MISS_STT="
set "MISS_TTS="
if not defined REP_DEC set "MISS_DEC="
if not defined REP_BROWSER set "MISS_BROWSER="
set "MISS_POSIX="

:do_optionals
set "HIVEMIND_NO_PAUSE=1"
if defined MISS_STT (
    echo.
    echo  --- speech to text -----------------------------------------
    call "%~dp0setup_voice.bat"
)
if not defined MISS_TTS goto after_tts
echo.
echo  --- text to speech -----------------------------------------
echo   [W] Underdog Woof  recommended, ~41 MB, no Hugging Face login
echo   [P] Pocket TTS     gated model, the setup walks you through the login
set "TTS_ARG=--woof"
choice /c WP /n /m "  Provider [W/P]: "
if errorlevel 2 if not errorlevel 3 set "TTS_ARG=--tts"
call "%~dp0setup_voice.bat" %TTS_ARG%
:after_tts
set "HIVEMIND_NO_PAUSE="
if not defined MISS_DEC goto after_dec
echo.
echo  --- routing decider ----------------------------------------
echo   Model: fastino/GLiNER2.5-Decide
echo   Package: gliner2[local] + CPU PyTorch
if not exist "requirements-decider.txt" goto dec_fetch_weights
if defined HAVE_DEC_PKG goto dec_fetch_weights
if not defined UV_EXE (
    echo   [WARN] uv is not available - the routing decider package was not installed.
    echo          Run install.bat once ^(it provisions uv^), then re-run update.bat.
    goto after_dec
)
echo   Installing with uv: "%UV_EXE%" pip install --python "%PY%" -r requirements-decider.txt ^(CPU torch^)
"%UV_EXE%" pip install --python "%PY%" --index-url https://download.pytorch.org/whl/cpu torch --quiet
if errorlevel 1 "%UV_EXE%" pip install --python "%PY%" torch --quiet
"%UV_EXE%" pip install --python "%PY%" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt
if errorlevel 1 "%UV_EXE%" pip install --python "%PY%" -r requirements-decider.txt
"%PY%" -c "import torch, gliner2; from gliner2 import AutoExtractor" >nul 2>&1
if errorlevel 1 (
    echo   [INFO] Decider import check failed after fast install - repairing with --reinstall...
    "%UV_EXE%" pip install --reinstall --python "%PY%" --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple --index-strategy unsafe-best-match -r requirements-decider.txt
    if errorlevel 1 "%UV_EXE%" pip install --reinstall --python "%PY%" -r requirements-decider.txt
)
"%PY%" -c "import torch, gliner2; from gliner2 import AutoExtractor" >nul 2>&1
if errorlevel 1 (
    echo   [WARN] routing decider package install failed or remained incomplete.
    echo          Run this yourself to see the exact import error:
    echo            "%PY%" -c "import torch, gliner2; from gliner2 import AutoExtractor"
    goto after_dec
)
echo   [OK] routing decider package installed.
:dec_fetch_weights
if defined HAVE_DEC goto after_dec
if defined UV_EXE for %%D in ("%UV_EXE%") do set "PATH=%PATH%;%%~dpD"
"%PY%" deploy\fetch_decider.py
:after_dec
if defined MISS_BROWSER (
    echo.
    echo  --- browser tool -------------------------------------------
    REM idempotent: installs only what this playwright build is missing
    "%PY%" -m playwright install chromium
    if errorlevel 1 echo   [WARN] Chromium download failed - the browser tool stays off.
)
if defined MISS_POSIX (
    echo.
    echo  --- POSIX tools --------------------------------------------
    echo   Installing Microsoft Core Utils ^(~5 MB, Microsoft Store^)...
    where winget >nul 2>&1
    if errorlevel 1 (
        echo   [SKIP] winget not found - install Git Bash or Microsoft CoreUtils manually.
    ) else (
        winget install --id Microsoft.CoreUtils -e --silent --accept-package-agreements --accept-source-agreements
        if errorlevel 1 winget install --source msstore --id 9NBLGGH4R32N --silent --accept-package-agreements --accept-source-agreements
    )
    where grep >nul 2>&1
    if errorlevel 1 echo   [NOTE] Core Utils may need a fresh login before grep is on PATH.
)

:browser_refresh_check
REM BROWSER-MATCH (2026-11-02): an update refreshes requirements, which can
REM bump playwright past the installed browser build - then every launch fails
REM with "Executable doesn't exist ... chromium_headless_shell-<new>". This run
REM is idempotent (no download when the build matches) and cheap, so it always
REM happens, not only when the component looks missing.
if defined HAVE_BROWSER (
    echo.
    echo  --- browser engine -------------------------------------------
    "%PY%" -m playwright install chromium
    if errorlevel 1 echo   [WARN] Browser refresh failed - the browser tool stays off.
)

echo.
echo  Optional components handled.
echo.
endlocal
goto :eof

:ask_one
REM %1 = flag to clear on "no", %2 = name shown to the user
choice /c YN /n /m "  Install %~2? [Y/N] "
if errorlevel 2 set "%~1="
goto :eof

:check_engine
REM Knows every installed model? Asks for an update only when one is needed.
if exist "%~dp0check_engine.py" "%PY%" "%~dp0check_engine.py" %1
echo.
goto :eof
