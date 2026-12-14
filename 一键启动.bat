@echo off
REM One-click startup: WeChat + wechatbot-new WebUI + browser.
start "" "C:\Program Files\Tencent\Weixin\Weixin.exe"
timeout /t 5 /nobreak >nul
start "" "E:\01-CC\030-wxBot\wechatbot-new\start_webui.bat"
timeout /t 8 /nobreak >nul
start "" "http://127.0.0.1:5000/assistant"
