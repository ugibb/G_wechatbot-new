@echo off
REM Start the Web UI (config_editor.py) using the repo-local .venv.
REM Paths are relative to this file's directory so the folder can move.
REM Keep this file ASCII-only: cmd.exe mis-parses non-ASCII bytes in .bat.
cd /d "%~dp006-src"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set "PATH=%~dp0.venv\Scripts;%PATH%"
if not exist "%~dp005-log\logs" mkdir "%~dp005-log\logs"
"%~dp0.venv\Scripts\python.exe" -X utf8 config_editor.py >> "%~dp005-log\logs\webui.log" 2>&1
