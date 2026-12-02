# 启动 scene30 复跑实例（端口 15802）。可从任意目录执行；日志写在本脚本同目录（*.log 已被 .gitignore 忽略）。
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$env:COC_PLAYTEST_DB_USER=[Environment]::GetEnvironmentVariable('COC_PLAYTEST_DB_USER','User')
$env:COC_PLAYTEST_DB_PASSWORD=[Environment]::GetEnvironmentVariable('COC_PLAYTEST_DB_PASSWORD','User')
Set-Location $root
& (Join-Path $root 'venv\Scripts\python.exe') -X utf8 scripts\playtest.py serve --instance scene30 --port 15802 --harness-version 35 --room-materials --public-room-directory --budget-multiplier 2 1>> (Join-Path $PSScriptRoot 'scene30.log') 2>> (Join-Path $PSScriptRoot 'scene30.err.log')
