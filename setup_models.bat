@echo off
setlocal DisableDelayedExpansion
set "MODELS_DIR="
if not "%~1"=="" for %%I in ("%~1") do set "MODELS_DIR=%%~fI"
cd /d "%~dp0"

echo.
echo  +=============================================================+
echo  ^|    HIVEMIND - MODEL SETUP                                   ^|
echo  ^|    Download / register GGUF models                          ^|
echo  +=============================================================+
echo.
echo  Registers and downloads the GGUF models used by HiveMind.
echo  Target folder: argument 1 ^> env HIVEMIND_MODELS_DIR ^> settings.json ^> \models
echo.

REM ---- Models folder: arg > env > interactive prompt (Enter = the configured folder) ----
REM This is the ONLY place the folder is asked. install.bat calls this script
REM without arguments, so the prompt appears exactly once during an install.
if "%MODELS_DIR%"=="" set "MODELS_DIR=%HIVEMIND_MODELS_DIR%"
if not "%MODELS_DIR%"=="" goto models_dir_clean
set "DEFAULT_DIR="
for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "if (Test-Path settings.json) { (Get-Content settings.json -Raw -Encoding UTF8 | ConvertFrom-Json).models_dir }"`) do set "DEFAULT_DIR=%%D"
if not defined DEFAULT_DIR set "DEFAULT_DIR=%~dp0models"
echo  Where should models be downloaded / searched?
echo  Existing GGUFs in that folder get registered automatically.
echo.
set "MODELS_DIR="
set /p "MODELS_DIR=Folder [Enter = %DEFAULT_DIR%]: "
if "%MODELS_DIR%"=="" set "MODELS_DIR=%DEFAULT_DIR%"

:models_dir_clean
REM Strip outer/embedded quotes safely without EnableDelayedExpansion (protects `!` in paths).
set "MODELS_DIR=%MODELS_DIR:"=%"

echo  Target folder: %MODELS_DIR%
if not exist "%MODELS_DIR%" (
    echo  Folder does not exist - it will be created.
    mkdir "%MODELS_DIR%" 2>nul
)
REM MKDIR-GUARD (2026-11-04): a failed mkdir (typo path, blocked name) used to
REM vanish behind 2>nul - the script then "registered" a folder that was never
REM created and fetch_models crashed on it. Fail loudly instead.
if not exist "%MODELS_DIR%" (
    echo  [ERROR] Could not create the models folder.
    echo  Check the path - a typo would create a folder somewhere else.
    echo.
    if not defined HIVEMIND_NO_PAUSE (echo  Press any key to continue... & pause >nul)
    exit /b 1
)
echo.

REM ---- Find Python (venv preferred, then py -3.14 / known paths / PATH) ----
set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY (
    py -3.14 --version >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%X in ('py -3.14 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%X"
    )
)
if not defined PY if exist "C:\Program Files\Python314\python.exe" set "PY=C:\Program Files\Python314\python.exe"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python314\python.exe" set "PY=%LocalAppData%\Programs\Python\Python314\python.exe"
if not defined PY (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo.
    echo  [ERROR] Python not found. Please run install.bat first.
    echo.
    if not defined HIVEMIND_NO_PAUSE (echo  Press any key to continue... & pause >nul)
    exit /b 1
)

set "STEP_OK=1"
:menu
REM ---- Catalog: single source of truth is fetch_models.py SPECS ----
echo.
echo  WHAT CAN BE INSTALLED
echo  ====================================================================
echo.
"%PY%" deploy\fetch_models.py --print-essential
echo  HOW TO PROCEED
echo  ====================================================================
echo.
echo    [E]  essential set - the 3 recommended default models above
echo    [S]  pick single models from the full catalog [1]-[10] (any model can be tried)
echo    [D]  everything missing from the catalog (all 10 models)
echo    [C]  add your own model, with a config
echo    [R]  register an existing models folder, no download
echo    [A]  abort
echo.
echo    Vision projectors and MTP drafters are downloaded with their model.
echo.
choice /c DESCRA /m "Your choice"
if errorlevel 6 goto abort
if errorlevel 5 goto import_only
if errorlevel 4 goto custom_add
if errorlevel 3 goto select_single
if errorlevel 2 goto essential_set

echo.
"%PY%" deploy\fetch_models.py --models-dir "%MODELS_DIR%" --only-missing
if errorlevel 1 (
    set "STEP_OK=0"
    echo   [WARN] Model download returned errors - see above.
)
goto more_models

:essential_set
echo.
echo  Essential set only. Answering "n" to a model skips it completely.
echo.
"%PY%" deploy\fetch_models.py --models-dir "%MODELS_DIR%" --only-missing --essential
if errorlevel 1 (
    set "STEP_OK=0"
    echo   [WARN] Essential model download returned errors - see above.
)
goto more_models

:select_single
echo.
echo  SINGLE MODELS
echo  ====================================================================
echo.
"%PY%" deploy\fetch_models.py --print-catalog
echo  Enter the numbers, comma-separated (e.g. 1,4).
echo  Empty input = register the folder only, no download.
echo.
set "MODELS_SEL="
set /p "MODELS_SEL=Numbers: "
if "%MODELS_SEL%"=="" goto import_only
set "MODELS_SEL=%MODELS_SEL: =,%"
"%PY%" deploy\fetch_models.py --models-dir "%MODELS_DIR%" --only "%MODELS_SEL%"
if errorlevel 1 (
    set "STEP_OK=0"
    echo   [WARN] Model download returned errors - see above.
)
goto more_models

:custom_add
echo.
echo  --------------------------------------------------------------
echo   Custom model: interactive assistant for adding your own model
echo   WITH a config (capabilities, context, launch settings).
echo   Writes: models.json + model_configs\models\^<name^>.json
echo   Optional: assign it to an agent role in settings.json.
echo  --------------------------------------------------------------
echo.
"%PY%" deploy\add_model.py "%MODELS_DIR%"
if errorlevel 1 (
    set "STEP_OK=0"
    echo   [WARN] Custom model setup returned errors or was aborted.
)
goto more_models

:import_only
echo.
REM Scan-only: auto-detect own models and register them in models.json.
REM No download, no network access needed.
"%PY%" deploy\fetch_models.py --models-dir "%MODELS_DIR%" --scan-only
if errorlevel 1 (
    set "STEP_OK=0"
    echo   [WARN] Model folder scan returned errors - see above.
)

:more_models
set "STEP_DONE=1"
REM Step finished. Ask explicitly: more models, or move on. Two named keys beat
REM a [Y/N] that does not say what "no" does.
echo.
echo  --------------------------------------------------------------------
echo   Step finished. What now?
echo.
echo     [M]  download more models (back to the list)
echo     [P]  proceed (finish this step)
echo  --------------------------------------------------------------------
echo.
choice /c MP /n /m "Your choice [M/P] "
if not errorlevel 2 goto menu
goto done

:abort
REM After a finished step the roles still have to be assigned.
if defined STEP_DONE goto done
echo.
echo  Aborted - nothing was downloaded.
exit /b 0

:done
echo.
REM Wire the agent roles to what is on disk. Only empty or uninstalled slots
REM are touched; a model the user picked stays. Runs before the first start so
REM a default install is configured the moment the models land.
"%PY%" deploy\apply_model_defaults.py
REM ERROR-SURFACE (2026-11-04): a failure here used to be followed by an
REM unconditional "Done" - the roles were simply not configured. Say so.
if errorlevel 1 (
    echo   [WARN] apply_model_defaults.py failed - agent roles were not
    echo          auto-configured. Models are still usable; pick them in
    echo          Settings -^> Models or run setup_models.bat again.
)
echo.
if "%STEP_OK%"=="0" (
    echo  Finished with warnings. Check messages above before starting HiveMind.
) else (
    echo  Done. models.json was populated from the models folder.
)
echo  Then start HiveMind with start_hivemind.bat
echo.
if not defined HIVEMIND_NO_PAUSE (
    echo  Press any key to continue...
    pause >nul
)
