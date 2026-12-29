$ErrorActionPreference = "SilentlyContinue"
Unregister-ScheduledTask -TaskName "DailyWeb_Morning_Update" -Confirm:$false
Unregister-ScheduledTask -TaskName "DailyWeb_Local_Server" -Confirm:$false
Write-Host "已移除 DailyWeb 的 Windows 计划任务。" -ForegroundColor Yellow
