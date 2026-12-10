$ErrorActionPreference = 'SilentlyContinue'
$dir = 'C:\Program Files\Tencent\Weixin\4.2.1.11'
Rename-Item "$dir\WeixinUpdate.exe" 'WeixinUpdate.exe.bak'
$names = (Get-ChildItem "$dir\WeixinUpdate*").Name -join ', '
$names | Out-File -Encoding utf8 "$env:TEMP\wxrename.log"
