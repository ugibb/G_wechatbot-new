@echo off
REM Start the Web UI (config_editor.py) using the repo-local .venv.
REM Paths are relative to this file's directory so the folder can move.
REM Keep this file ASCII-only: cmd.exe mis-parses non-ASCII bytes in .bat.
cd /d "%~dp006-src"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set "PATH=%~dp0.venv\Scripts;%PATH%"
if not exist "%~dp005-log\logs" mkdir "%~dp005-log\logs"
REM Local-only files are not in git any more: config.py holds real nicknames, .env holds keys.
if not exist "config.py" if exist "config.example.py" copy /y "config.example.py" "config.py" >nul
if not exist ".env" if exist ".env.example" copy /y ".env.example" ".env" >nul
if not exist "config.py" echo [WARN] config.py missing and no template to copy from>&2
if not exist ".env" echo [WARN] .env missing - model API keys will stay empty until you create it from .env.example>&2
"%~dp0.venv\Scripts\python.exe" -X utf8 config_editor.py >> "%~dp005-log\logs\webui.log" 2>&1
