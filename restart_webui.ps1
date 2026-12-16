$ErrorActionPreference = 'SilentlyContinue'
# Restart the Web UI. Paths follow this script's folder, not the caller's cwd.
$root = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*config_editor.py*' }
foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force }
Start-Sleep -Milliseconds 900
Start-Process -FilePath (Join-Path $root 'start_webui.bat') -WorkingDirectory $root -WindowStyle Hidden
Start-Sleep -Seconds 8
(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*config_editor.py*' } | Measure-Object).Count |
    Out-File -Encoding utf8 (Join-Path $root '05-log\logs\restart_webui.txt')
