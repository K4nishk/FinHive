@echo off
setlocal EnableExtensions DisableDelayedExpansion
REM Loan Manager -- Windows launcher.
REM
REM   run_windows.bat              start the app on your real ledger
REM   run_windows.bat demo         start on the synthetic demo ledger
REM   run_windows.bat demo-reset   reseed the demo ledger, then start
REM   run_windows.bat --no-api     start the app with its web API off. The API runs
REM                                inside the app on 127.0.0.1:8765 by default; --api is
REM                                accepted and does nothing
REM   run_windows.bat --smoke      set up, run a self-check offscreen against a
REM                                throwaway data folder, exit 0 if it passes
REM   run_windows.bat web          start the web app WITHOUT the desktop window: the service
REM                                runs in a minimised window titled "FinHive Web - close to
REM                                stop", and the browser opens at http://127.0.0.1:8765/ once it
REM                                answers. Close that window to stop it. Combines with demo.
REM
REM Every step checks its exit code and stops with a plain message that names
REM the step. Each step is logged to data\logs\launcher.log (no secrets: values
REM from .env and the environment are never written or echoed).
REM
REM Delayed expansion is OFF on purpose: values read from .env may contain "!".
REM This file must keep CRLF line endings (see .gitattributes).

echo === Loan Manager -- Windows Launcher ===

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "LOG_DIR=%APP_DIR%\data\logs"
set "LOG_FILE=%LOG_DIR%\launcher.log"
set "VENV_DIR=%APP_DIR%\.venv"
set "VPY=%VENV_DIR%\Scripts\python.exe"
set "SMOKE=0"
set "MODE="
set "NOAPI="
set "WEB="
set "FAIL_STEP="
set "VENV_RECREATED=0"

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1

:parse_args
for %%a in (%*) do call :take_arg "%%~a"
goto :args_done
:take_arg
if /i "%~1"=="--smoke" set "SMOKE=1"
if /i "%~1"=="--no-api" set "NOAPI=--no-api"
if /i "%~1"=="demo" set "MODE=demo"
if /i "%~1"=="demo-reset" set "MODE=demo-reset"
if /i "%~1"=="web" set "WEB=1"
exit /b 0
:args_done
if "%SMOKE%"=="1" set "FINHIVE_NO_PAUSE=1"

call :log "---- launcher start, smoke=%SMOKE% noapi=%NOAPI% mode=%MODE% web=%WEB%"

REM ---- Step 1: folder path length -------------------------------------------
set "LEN_S=%APP_DIR%"
set "LEN_N=0"
:len_loop
if not defined LEN_S goto :len_done
set "LEN_S=%LEN_S:~1%"
set /a LEN_N+=1
goto :len_loop
:len_done
call :log "folder path length %LEN_N%"
if %LEN_N% GTR 150 (
    echo WARNING: this folder path is %LEN_N% characters long.
    echo          Windows stops at 260 characters, and Python packages nest deeply,
    echo          so installs can fail. Move the repository somewhere short such as
    echo          C:\FinHive, or turn on long paths in Windows.
    call :log "WARNING long folder path"
)

REM ---- Step 2: find Python --------------------------------------------------
REM One supported range, 3.11 to 3.13 (decisions Q24, Q25), 3.13 preferred. "py -3" and
REM "python" are used only if their version is in range.
set "PYTHON_CMD="
set "SAW_OUT=0"
set "SAW_STUB=0"
for %%c in ("py -3.13" "py -3.12" "py -3.11" "py -3" "python") do call :try_python "%%~c"
if not defined PYTHON_CMD goto :no_python
echo Using: %PYTHON_CMD%
call :log "python found: %PYTHON_CMD%"
goto :python_ok

:try_python
if defined PYTHON_CMD exit /b 0
set "CAND=%~1"
%CAND% -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 3)" >nul 2>&1
set "CAND_RC=%errorlevel%"
if "%CAND_RC%"=="0" set "PYTHON_CMD=%CAND%"
if "%CAND_RC%"=="3" set "SAW_OUT=1"
if not "%CAND_RC%"=="0" if "%CAND%"=="python" call :check_stub
exit /b 0

:check_stub
REM The Microsoft Store "python" is a stub in WindowsApps that opens the Store
REM or prints a hint instead of running Python. It fails the version probe above.
where python 2>nul | findstr /i "\\WindowsApps\\" >nul 2>&1
if not errorlevel 1 set "SAW_STUB=1"
exit /b 0

:no_python
echo ERROR: Python 3.11 to 3.13 is required, and no usable one was found.
if "%SAW_OUT%"=="1" echo        A Python is installed, but its version is outside 3.11 to 3.13.
if "%SAW_STUB%"=="1" echo        "python" here is the Microsoft Store stub, which does not run Python.
echo        Install Python 3.13, the recommended version, from https://www.python.org/downloads/ and tick
echo        "Add python.exe to PATH" and "py launcher", then run this again.
set "FAIL_STEP=finding Python 3.11 to 3.13 (tried py -3.13, py -3.12, py -3.11, py -3, python)"
goto :die

:python_ok

REM ---- Step 3: .env next to this launcher ------------------------------------
set "ENV_N=0"
if not exist "%APP_DIR%\.env" goto :env_done
REM KEY=VALUE per line; lines starting with # are skipped. A variable already set
REM in the environment wins. Values are never echoed or logged.
for /f "usebackq eol=# tokens=1,* delims==" %%a in ("%APP_DIR%\.env") do if not defined %%a set "%%a=%%b" & set /a ENV_N+=1
:env_done
call :log ".env loaded, %ENV_N% variable(s) set (values not logged)"
if "%ENV_N%"=="0" if exist "%APP_DIR%\.env" echo Note: .env found, but it set no new variables.
if not "%ENV_N%"=="0" echo Loaded %ENV_N% setting(s) from .env

REM ---- Step 4: virtual environment ------------------------------------------
:ensure_venv
if not exist "%VPY%" goto :create_venv
"%VPY%" -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)" >nul 2>&1
if errorlevel 1 goto :bad_venv
goto :venv_ready

:bad_venv
if "%VENV_RECREATED%"=="1" set "FAIL_STEP=repairing the virtual environment (it still does not work after being recreated)" & goto :die
echo The existing .venv does not work. Recreating it.
call :log "existing .venv unusable, recreating"
rmdir /s /q "%VENV_DIR%" >nul 2>&1
if exist "%VENV_DIR%" set "FAIL_STEP=removing the broken .venv folder (close anything using it, then delete it by hand)" & goto :die
set "VENV_RECREATED=1"

:create_venv
echo Creating virtual environment...
call :log "creating .venv"
%PYTHON_CMD% -m venv "%VENV_DIR%"
if errorlevel 1 set "FAIL_STEP=creating the virtual environment" & goto :die
call :log ".venv created"

:venv_ready

REM ---- Step 5: install ------------------------------------------------------
:install
echo Installing requirements...
call :log "pip upgrade"
"%VPY%" -m pip install --disable-pip-version-check -q --upgrade pip
if errorlevel 1 echo WARNING: could not upgrade pip; continuing with the installed one.
if errorlevel 1 call :log "WARNING pip upgrade failed"

call :log "pip install requirements.txt"
"%VPY%" -m pip install --disable-pip-version-check -q -r "%APP_DIR%\requirements.txt"
if errorlevel 1 set "FAIL_STEP=installing requirements.txt (the pip error is above)" & goto :die
call :log "requirements installed"

REM finhive supplies encryption at rest (ARB D-15). Installed from a path derived
REM from THIS SCRIPT's location, never a relative path inside requirements.txt.
call :log "pip install -e finhive"
"%VPY%" -m pip install --disable-pip-version-check -q -e "%APP_DIR%\..\.."
if errorlevel 1 set "FAIL_STEP=installing the finhive package (the pip error is above)" & goto :die
call :log "finhive installed"

REM ---- Step 6: prove the venv works -----------------------------------------
"%VPY%" -c "import PySide6, sqlalchemy, cryptography" >nul 2>&1
if not errorlevel 1 goto :venv_proved
call :log "import check failed (PySide6, sqlalchemy, cryptography)"
if "%VENV_RECREATED%"=="1" set "FAIL_STEP=checking that PySide6, sqlalchemy and cryptography import (they do not, even in a fresh .venv)" & goto :die
echo The .venv cannot import its packages. Recreating it.
rmdir /s /q "%VENV_DIR%" >nul 2>&1
if exist "%VENV_DIR%" set "FAIL_STEP=removing the broken .venv folder (close anything using it, then delete it by hand)" & goto :die
set "VENV_RECREATED=1"
goto :create_venv
:venv_proved
call :log "venv import check passed"

REM ---- Step 7: self-check (--smoke) -----------------------------------------
cd /d "%APP_DIR%"
if not "%SMOKE%"=="1" goto :after_smoke
echo Running the self-check ^(offscreen, throwaway data folder^)...
call :log "self-check start"
"%VPY%" -m loan_manager.selfcheck
if errorlevel 1 set "FAIL_STEP=the offscreen self-check (loan_manager.selfcheck; its output is above)" & goto :die
call :log "self-check passed"
echo Smoke run passed.
exit /b 0
:after_smoke

REM ---- Step 8: encryption key note ------------------------------------------
REM With no FINHIVE_KEY_VERSION in the environment, the app creates
REM data\encryption\master_key.key on first launch and reuses it after that
REM (F-006). See docs\AskFinHive_instructions.md and docs\KEY_MANAGEMENT.md.
if not defined FINHIVE_KEY_VERSION echo Encryption key file: %APP_DIR%\data\encryption\master_key.key
if not defined FINHIVE_KEY_VERSION echo   Created on first launch if missing. Back it up - without it your data cannot be read.
if not defined OPENROUTER_API_KEY echo Note: OPENROUTER_API_KEY is not set, so Ask FinHive will say it is not configured. Put it in .env next to this launcher.

REM ---- Step 9: demo ledger --------------------------------------------------
REM "demo" seeds a synthetic 27-loan ledger outside data\ on first use; "demo-reset"
REM reseeds it. Override the location with FINHIVE_DEMO_DB. Without an argument the
REM app opens your real ledger.
if "%MODE%"=="" goto :run_app
if not defined FINHIVE_DEMO_DB set "FINHIVE_DEMO_DB=%USERPROFILE%\finhive-demo\demo.db"
for %%d in ("%FINHIVE_DEMO_DB%") do if not exist "%%~dpd" mkdir "%%~dpd"
REM Seed with FINHIVE_DB_PATH unset: the seeder refuses to overwrite the database
REM the app is currently pointed at.
set "FINHIVE_DB_PATH="
if /i "%MODE%"=="demo-reset" goto :seed_reset
if exist "%FINHIVE_DEMO_DB%" goto :seed_done
goto :seed_new
:seed_reset
call :log "reseeding demo ledger"
"%VPY%" -m loan_manager.infrastructure.seed --db "%FINHIVE_DEMO_DB%" --replace
if errorlevel 1 set "FAIL_STEP=resetting the demo ledger (the message above says why)" & goto :die
goto :seed_done
:seed_new
call :log "seeding demo ledger"
"%VPY%" -m loan_manager.infrastructure.seed --db "%FINHIVE_DEMO_DB%"
if errorlevel 1 set "FAIL_STEP=creating the demo ledger (the message above says why)" & goto :die
:seed_done
set "FINHIVE_DB_PATH=%FINHIVE_DEMO_DB%"
echo Using the demo ledger: %FINHIVE_DB_PATH%

REM ---- Step 10: run ---------------------------------------------------------
REM The desktop hosts the HTTP API itself (wave 4, decisions Q9 and Q84): one process, on
REM 127.0.0.1:8765 only, never every interface. --no-api turns it off. --api (wave 2: serve the
REM API INSTEAD of the desktop) is accepted and does nothing now.
:run_app
if "%WEB%"=="1" goto :run_web
echo Starting Loan Manager...
call :log "starting app noapi=%NOAPI%"
"%VPY%" -m loan_manager.main %NOAPI%
set "APP_RC=%errorlevel%"
call :log "app exited with code %APP_RC%"
if not "%APP_RC%"=="0" echo The app exited with code %APP_RC%. The message above, and data\logs\app.log, say why.
if not defined FINHIVE_NO_PAUSE pause
exit /b %APP_RC%

REM ---- Step 10, web: the web app without the desktop (lane SYNC, decisions Q124, Q125) ------
REM The service gets its own window, started minimised; it opens the browser once it answers
REM (--open-browser) and, if it cannot start, shows its window again and waits for Enter
REM (--keep-window). Closing that window stops the service. This window closes now. Nothing
REM here makes it start with Windows.
:run_web
echo Starting FinHive Web in its own window, "FinHive Web - close to stop".
echo The browser opens at http://127.0.0.1:8765/ when it is ready.
call :log "starting web service"
start "FinHive Web - close to stop" /min "%VPY%" -m loan_manager.web_service --open-browser --keep-window
if errorlevel 1 set "FAIL_STEP=starting the FinHive Web window" & goto :die
call :log "web service window started"
exit /b 0

:die
echo.
echo ERROR: the launcher stopped at this step: %FAIL_STEP%
echo        Log: %LOG_FILE%
call :log "FAILED: %FAIL_STEP%"
if not defined FINHIVE_NO_PAUSE pause
exit /b 1

:log
>>"%LOG_FILE%" echo %DATE% %TIME% %~1
exit /b 0
