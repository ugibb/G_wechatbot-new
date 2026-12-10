@echo off
cd /d E:\01-CC\030-wxBot\wechatbot-new
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set PATH=E:\01-CC\030-wxBot\wechatbot-new\.venv\Scripts;%PATH%
if not exist logs mkdir logs
.venv\Scripts\python.exe -X utf8 config_editor.py >> logs\webui.log 2>&1
