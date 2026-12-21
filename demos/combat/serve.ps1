param([int]$Port = 15830, [string]$NodePath = '')
$ErrorActionPreference = 'Stop'
$demoRoot = $PSScriptRoot
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $demoRoot '..\..')).Path
$demoOutput = Join-Path $demoRoot 'results\local'
New-Item -ItemType Directory -Path $demoOutput -Force | Out-Null
Set-Location -LiteralPath $projectRoot
if ($NodePath) { $env:COC_COMBAT_NODE = $NodePath }
# Windows PowerShell treats redirected native stderr as ErrorRecords.
$ErrorActionPreference = 'Continue'
& (Join-Path $projectRoot 'venv\Scripts\python.exe') -X utf8 (Join-Path $demoRoot 'src\app.py') --port $Port 1>> (Join-Path $demoOutput 'server.log') 2>> (Join-Path $demoOutput 'server-error.log')
exit $LASTEXITCODE
