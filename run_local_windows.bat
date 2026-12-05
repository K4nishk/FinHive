@echo off
setlocal enabledelayedexpansion
:: run_local_windows.bat -- FinHive M1a local launcher (Windows). [KCH-90]
::
:: Mirrors the MVP1 launcher conventions (src\Loan Manager\run_windows.bat): a
:: readable version-check failure, a project-local .venv, quiet installs.
::
:: KCH-90's acceptance criteria is "a clean machine reaches a working local
:: app from a single command" -- migrations, the service-account seed, and
:: the API all have to actually run for that to be true. Their
:: infrastructure lands in separate tickets (migration runner: KCH-91,
:: service-account seed: KCH-94, FastAPI app: KCH-102). Until all three
:: exist, this script FAILS rather than silently launching an SPA-only app
:: and calling it done. Pass --allow-partial (or set ALLOW_PARTIAL_SETUP=1)
:: to opt into that partial run anyway for frontend-only work -- see
:: docs\LOCAL_SETUP_WINDOWS.md.

set ALLOW_PARTIAL=%ALLOW_PARTIAL_SETUP%
if "%ALLOW_PARTIAL%"=="" set ALLOW_PARTIAL=0
if "%~1"=="--allow-partial" set ALLOW_PARTIAL=1

REM Default: start the Loan Manager desktop app (MVP1 / MVP1.1 Ask FinHive),
REM which is what people test today. The paused MVP2 web flow below runs only
REM with --web. Arguments pass through, so "run_local_windows.bat demo" works, and so
REM does "run_local_windows.bat --no-api": the desktop app hosts the API on 127.0.0.1:8765
REM unless --no-api is given.
set RUN_WEB=0
for %%a in (%*) do if /i "%%~a"=="--web" set RUN_WEB=1
if "!RUN_WEB!"=="0" (
    echo Starting the Loan Manager desktop app ^(MVP1 / MVP1.1 Ask FinHive^).
    echo For the paused MVP2 web app instead: run_local_windows.bat --web
    echo The desktop app serves the local HTTP API on 127.0.0.1:8765; turn it off with: run_local_windows.bat --no-api
    echo.
    call "%~dp0src\Loan Manager\run_windows.bat" %*
    exit /b !errorlevel!
)

echo === FinHive -- Windows Local Setup ^(MVP2 web app, paused^) ===
echo.
echo NOTE: --web starts the FinHive WEB app, which is not runnable yet.
echo       For the Loan Manager desktop app ^(MVP1 / MVP1.1 Ask FinHive^) run without --web, or:
echo           src\Loan Manager\run_windows.bat
echo       Guide: docs\AskFinHive_instructions.md
echo.

set ROOT_DIR=%~dp0
cd /d "%ROOT_DIR%"

:: --- Python discovery: py -3.13, py -3.12, py -3.11, then py -3 and python (3.11 to 3.13 only) ---
set "LOG_DIR=%ROOT_DIR%ops\logs"
set "LOG_FILE=%LOG_DIR%\launcher.log"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
call :log "---- web launcher start"
set "PYTHON_CMD="
set "SAW_OUT=0"
set "SAW_STUB=0"
for %%c in ("py -3.13" "py -3.12" "py -3.11" "py -3" "python") do call :try_python "%%~c"
if defined PYTHON_CMD goto :found_python

echo ERROR: Python 3.11 to 3.13 is required, and no usable one was found.
if "%SAW_OUT%"=="1" echo        A Python is installed, but its version is outside 3.11 to 3.13.
if "%SAW_STUB%"=="1" echo        "python" here is the Microsoft Store stub, which does not run Python.
echo        Install Python 3.13, the recommended version, from https://www.python.org/downloads/ and tick
echo        "Add python.exe to PATH" and "py launcher", then run this again.
call :log "FAILED: no usable Python"
pause
exit /b 1

:try_python
if defined PYTHON_CMD exit /b 0
set "CAND=%~1"
%CAND% -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 3)" >nul 2>&1
set "CAND_RC=%errorlevel%"
if "%CAND_RC%"=="0" set "PYTHON_CMD=%CAND%"
if "%CAND_RC%"=="3" set "SAW_OUT=1"
if not "%CAND_RC%"=="0" if "%CAND%"=="python" where python 2>nul | findstr /i "\\WindowsApps\\" >nul 2>&1 && set "SAW_STUB=1"
exit /b 0

:log
>>"%LOG_FILE%" echo %DATE% %TIME% %~1
exit /b 0

:found_python
echo Using: !PYTHON_CMD!
call :log "python found: !PYTHON_CMD!"

:: --- Node version check (20 minimum, matches .github\workflows\ci.yml) ---
where node >nul 2>&1
if not !errorlevel! == 0 (
    echo ERROR: Node.js 20 or higher is required but was not found.
    echo Please install Node.js from https://nodejs.org/
    pause
    exit /b 1
)
for /f "tokens=1 delims=." %%n in ('node -e "console.log(process.versions.node)"') do set NODE_MAJOR=%%n
if !NODE_MAJOR! LSS 20 (
    echo ERROR: Node.js 20 or higher is required ^(found via node --version^).
    node --version
    echo Please install Node.js 20+ from https://nodejs.org/
    pause
    exit /b 1
)
echo Using: Node
node --version

:: --- Python virtual environment (recreated if it does not run) ---
set VENV_DIR=%ROOT_DIR%.venv
if not exist "!VENV_DIR!\Scripts\python.exe" goto :make_venv
"!VENV_DIR!\Scripts\python.exe" -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
if !errorlevel! == 0 goto :venv_ok
echo The existing .venv does not work. Recreating it.
call :log "existing .venv unusable, recreating"
rmdir /s /q "!VENV_DIR!" >nul 2>&1
if exist "!VENV_DIR!" (
    echo ERROR: could not remove the broken .venv. Close anything using it and delete it by hand.
    pause
    exit /b 1
)
:make_venv
echo Creating virtual environment...
!PYTHON_CMD! -m venv "!VENV_DIR!"
if not !errorlevel! == 0 (
    echo ERROR: failed to create the virtual environment.
    call :log "FAILED: creating .venv"
    pause
    exit /b 1
)
:venv_ok
call "!VENV_DIR!\Scripts\activate.bat"

echo Installing backend dependencies...
python -m pip install --disable-pip-version-check -q --upgrade pip
if not !errorlevel! == 0 echo WARNING: could not upgrade pip; continuing.
python -m pip install --disable-pip-version-check -q -e ".[dev]"
if not !errorlevel! == 0 (
    echo ERROR: "pip install -e .[dev]" failed. The pip error is above.
    call :log "FAILED: pip install -e .[dev]"
    pause
    exit /b 1
)
python -c "import finhive, sqlalchemy, cryptography" >nul 2>&1
if not !errorlevel! == 0 (
    echo ERROR: the .venv installed but finhive, sqlalchemy and cryptography do not import.
    echo        Delete the .venv folder and run this again.
    call :log "FAILED: import check"
    pause
    exit /b 1
)


:: --- Detect which stages have landed (before touching the database) ---
set MISSING_STAGES=
set MIGRATE_AVAILABLE=0
set SEED_AVAILABLE=0
set DEV_SERVER_AVAILABLE=0

python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('finhive.db.migrate') else 1)" >nul 2>&1
if !errorlevel! == 0 ( set MIGRATE_AVAILABLE=1 ) else ( set "MISSING_STAGES=!MISSING_STAGES! - migration runner (KCH-91)" )

python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('finhive.db.seed_service_account') else 1)" >nul 2>&1
if !errorlevel! == 0 ( set SEED_AVAILABLE=1 ) else ( set "MISSING_STAGES=!MISSING_STAGES! - service account seed (KCH-94)" )

python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('finhive.dev_server') else 1)" >nul 2>&1
if !errorlevel! == 0 ( set DEV_SERVER_AVAILABLE=1 ) else ( set "MISSING_STAGES=!MISSING_STAGES! - backend API (KCH-102)" )

if not "!MISSING_STAGES!"=="" (
    if not "!ALLOW_PARTIAL!"=="1" (
        echo ERROR: KCH-90 is not fully satisfiable yet -- missing:
        echo !MISSING_STAGES!
        echo This is a partial environment, not a working local app.
        echo Re-run once those land, or pass --allow-partial
        echo ^(or set ALLOW_PARTIAL_SETUP=1^) to launch SPA-only.
        echo.
        echo Testing the Loan Manager desktop app ^(MVP1 / MVP1.1^)? Run
        echo     src\Loan Manager\run_windows.bat
        pause
        exit /b 1
    )
    echo WARNING: PARTIAL SETUP -- proceeding without:
    echo !MISSING_STAGES!
)

:: Frontend install runs only once the KCH-90 gate has passed (F-002): a
:: refusal must not wait behind a slow npm install.
echo Installing frontend dependencies...
pushd "%ROOT_DIR%web"
call npm install --silent
if not !errorlevel! == 0 (
    echo ERROR: "npm install" failed in web\.
    popd
    pause
    exit /b 1
)
popd

:: --- Database: only required when a DB-dependent stage will run ---
set NEEDS_DB=0
if "!MIGRATE_AVAILABLE!"=="1" set NEEDS_DB=1
if "!SEED_AVAILABLE!"=="1" set NEEDS_DB=1
if "!DEV_SERVER_AVAILABLE!"=="1" set NEEDS_DB=1

if "!NEEDS_DB!"=="1" (
    if exist "%ROOT_DIR%ops\.env.local" (
        setlocal disabledelayedexpansion
        for /f "usebackq tokens=1,* delims==" %%a in ("%ROOT_DIR%ops\.env.local") do (
            echo %%a| findstr /b /c:"#" >nul
            if errorlevel 1 set "%%a=%%b"
        )
        setlocal enabledelayedexpansion
    )

    if defined DATABASE_URL (
        echo DATABASE_URL is set -- using the configured Supabase branch.
    ) else (
        where supabase >nul 2>&1
        if !errorlevel! == 0 (
            docker info >nul 2>&1
            if not !errorlevel! == 0 (
                echo ERROR: Supabase CLI needs a running Docker runtime.
                echo Start Docker Desktop and retry, or set DATABASE_URL
                echo in ops\.env.local to point at a Supabase branch.
                pause
                exit /b 1
            )
            echo Starting local Supabase ^(Postgres + Auth^)...
            call supabase start
            if not !errorlevel! == 0 (
                echo ERROR: "supabase start" failed.
                pause
                exit /b 1
            )
            set DATABASE_URL=postgresql://postgres:postgres@localhost:54322/postgres
        ) else (
            echo ERROR: no DATABASE_URL and no Supabase CLI found.
            echo Install it ^(https://supabase.com/docs/guides/cli^)
            echo or set DATABASE_URL in ops\.env.local.
            pause
            exit /b 1
        )
    )
)

:: --- Run landed stages ---
if "!MIGRATE_AVAILABLE!"=="1" (
    echo Applying migrations...
    python -m finhive.db.migrate
    if not !errorlevel! == 0 (
        echo ERROR: "python -m finhive.db.migrate" failed.
        pause
        exit /b 1
    )
)

if "!SEED_AVAILABLE!"=="1" (
    echo Seeding service account...
    python -m finhive.db.seed_service_account
    if not !errorlevel! == 0 (
        echo ERROR: "python -m finhive.db.seed_service_account" failed.
        pause
        exit /b 1
    )
)

:: --- Launch API and SPA together ---
set API_SHOULD_START=0
if "!DEV_SERVER_AVAILABLE!"=="1" if "!MISSING_STAGES!"=="" set API_SHOULD_START=1

if "!API_SHOULD_START!"=="1" (
    powershell -NoProfile -Command "try { (New-Object Net.Sockets.TcpClient('127.0.0.1', 8000)).Close(); exit 0 } catch { exit 1 }" >nul 2>&1
    if !errorlevel! == 0 (
        echo ERROR: port 8000 is already in use by another process.
        echo Stop whatever is listening on 8000 and re-run -- otherwise the
        echo readiness check below could mistake it for this run's API.
        pause
        exit /b 1
    )

    echo Starting API on http://localhost:8000 ...
    start "FinHive API" cmd /c "uvicorn finhive.dev_server:app --reload --port 8000"

    echo Waiting for the API to become ready...
    set API_READY=0
    for /l %%i in (1,1,30) do (
        if !API_READY! == 0 (
            powershell -NoProfile -Command "try { (New-Object Net.Sockets.TcpClient('127.0.0.1', 8000)).Close(); exit 0 } catch { exit 1 }" >nul 2>&1
            if !errorlevel! == 0 (
                set API_READY=1
            ) else (
                timeout /t 1 /nobreak >nul
            )
        )
    )
    if not !API_READY! == 1 (
        echo ERROR: the API did not bind to port 8000 within 30s.
        pause
        exit /b 1
    )
    echo API is ready.
) else (
    echo Starting the SPA only -- the backend API is not part of this run.
)

echo Starting SPA on http://localhost:5173 ...
pushd "%ROOT_DIR%web"
call npm run dev
popd
