# Register Windows Scheduled Tasks for DailyWeb:
# 1. DailyWeb_Morning_Update: Runs every day at 07:00 (with StartWhenAvailable catch-up + --if-missing)
# 2. DailyWeb_Local_Server: Starts local FastAPI server silently at logon

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$PythonwExe = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"

if (-not (Test-Path $PythonwExe)) {
    throw "未找到虚拟环境 $PythonwExe，请先在项目根目录执行 uv sync。"
}

# Task 1: Morning 07:00 Update (idempotent catch-up if PC was asleep/off at 07:00)
$updateAction = New-ScheduledTaskAction `
    -Execute $PythonwExe `
    -Argument "-m backend.pipeline --if-missing" `
    -WorkingDirectory $ProjectDir

$updateTrigger = New-ScheduledTaskTrigger -Daily -At 7:00AM
$updateSettings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask `
    -TaskName "DailyWeb_Morning_Update" `
    -Description "DailyWeb 每日 07:00 自动抓取并由本地 Ollama 模型生成晨报（含开机补跑）" `
    -Action $updateAction `
    -Trigger $updateTrigger `
    -Settings $updateSettings `
    -Force | Out-Null

# Task 2: Local Web Server at User Logon
$serverAction = New-ScheduledTaskAction `
    -Execute $PythonwExe `
    -Argument "-m backend.app" `
    -WorkingDirectory $ProjectDir

$serverTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$serverSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 365) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName "DailyWeb_Local_Server" `
    -Description "DailyWeb 本地浏览器主页服务 (http://127.0.0.1:18765)" `
    -Action $serverAction `
    -Trigger $serverTrigger `
    -Settings $serverSettings `
    -Force | Out-Null

Write-Host "已成功注册两个 Windows 计划任务（项目目录：$ProjectDir）：" -ForegroundColor Green
Write-Host "  1. DailyWeb_Morning_Update  -> 每天 07:00 自动运行（错过开机自动补跑）"
Write-Host "  2. DailyWeb_Local_Server    -> 登录 Windows 时静默启动本地主页服务 (127.0.0.1:18765)"
