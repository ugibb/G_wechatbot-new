$ErrorActionPreference = 'SilentlyContinue'
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*config_editor.py*' }
foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }
Start-Sleep -Milliseconds 900
Start-Process -FilePath 'E:\01-CC\030-wxBot\wechatbot-new\start_webui.bat' -WorkingDirectory 'E:\01-CC\030-wxBot\wechatbot-new' -WindowStyle Hidden
Start-Sleep -Seconds 8
(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*config_editor.py*' } | Measure-Object).Count | Out-File -Encoding utf8 logs\restart_webui.txt
