# Registers the scheduled task "qq-digital-life-backup": pulls the VPS data backup to D: every day at
# 04:40 (the VPS makes it at 04:10); if the PC was off then, it runs as soon as it can. Remove with:
#   Unregister-ScheduledTask -TaskName qq-digital-life-backup -Confirm:$false
$script = Join-Path $PSScriptRoot 'pull-backup.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At '04:40'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 10) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'qq-digital-life-backup' -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'qq-digital-life: pull the daily MaiBot data backup from the VPS to D:' -Force | Out-Null
Get-ScheduledTask -TaskName 'qq-digital-life-backup' | Select-Object TaskName, State
