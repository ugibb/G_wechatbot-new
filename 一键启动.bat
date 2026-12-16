@echo off
REM One-click startup: WeChat + wechatbot-new WebUI + browser.
REM Paths are relative to this file's directory so the folder can move.
REM Keep this file ASCII-only: cmd.exe mis-parses non-ASCII bytes in .bat.
set "ROOT=%~dp0"
if exist "C:\Program Files\Tencent\Weixin\Weixin.exe" (
    start "" "C:\Program Files\Tencent\Weixin\Weixin.exe"
) else (
    echo WeChat not found at the default path - start it manually and log in.
)
timeout /t 5 /nobreak >nul
start "" "%ROOT%start_webui.bat"
timeout /t 8 /nobreak >nul
start "" "http://127.0.0.1:5000/assistant"
