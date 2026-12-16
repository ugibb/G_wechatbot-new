@echo off
REM ============================================================================
REM Source deployment: build .venv and install everything from requirements.txt
REM Re-runnable: an existing .venv is kept, already-installed packages are
REM skipped by pip. Nothing here touches the system Python interpreter.
REM Keep this file ASCII-only: cmd.exe mis-parses non-ASCII bytes in .bat.
REM ============================================================================
setlocal
cd /d "%~dp0"

set "VENV=%~dp0.venv"
set "VPY=%VENV%\Scripts\python.exe"
set "PYTHONUTF8=1"

echo [1/4] Looking for a host Python (3.9+ 64-bit) ...
set "HOST="
where py >nul 2>&1
if not errorlevel 1 set "HOST=py -3"
if not defined HOST (
    where python >nul 2>&1
    if not errorlevel 1 set "HOST=python"
)
if not defined HOST (
    echo     [FAIL] No Python found on PATH. Install Python 3.9+ 64-bit,
    echo            tick "Add python.exe to PATH", then re-run this script.
    pause
    exit /b 1
)
%HOST% -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 9) and sys.maxsize > 2**32 else 1)" >nul 2>&1
if errorlevel 1 (
    echo     [FAIL] Host Python is too old or 32-bit. wechatauto needs 64-bit 3.9+.
    %HOST% -V
    pause
    exit /b 1
)
echo     host: OK

if not exist "%VPY%" (
    echo [2/4] Creating virtual environment at .venv ...
    %HOST% -m venv "%VENV%"
    if errorlevel 1 (
        echo     [FAIL] python -m venv failed.
        pause
        exit /b 1
    )
) else (
    echo [2/4] .venv already exists, keeping it.
)

echo [3/4] Installing dependencies from requirements.txt ...
"%VPY%" -m pip install --upgrade pip
if errorlevel 1 (
    echo     [FAIL] pip upgrade failed. Check network or proxy, then re-run.
    pause
    exit /b 1
)
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo     [FAIL] pip install failed. Check network or proxy, then re-run.
    pause
    exit /b 1
)

echo [4/4] Verifying imports ...
"%VPY%" -X utf8 -c "import flask, werkzeug, openai, psutil, filelock, requests, bs4, lxml, wechatauto; print('     deps OK')"
if errorlevel 1 (
    echo     [FAIL] A dependency could not be imported.
    pause
    exit /b 1
)
"%VPY%" -X utf8 -c "import importlib.metadata as m; print('     wechatauto-replica', m.version('wechatauto-replica'))"

echo.
echo Environment ready. Next step:
echo     start_webui.bat              start the Web UI only
echo     the one-click launcher bat   WeChat + Web UI + browser
pause
endlocal
