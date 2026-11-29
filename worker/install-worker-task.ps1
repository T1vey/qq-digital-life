# Registers the scheduled task "qq-digital-life-worker": runs run-worker.ps1 hidden at logon, as the
# current user, and restarts it if it stops. Remove with:
#   Unregister-ScheduledTask -TaskName qq-digital-life-worker -Confirm:$false
$script = Join-Path $PSScriptRoot 'run-worker.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'qq-digital-life-worker' -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'qq-digital-life: SSH tunnel to the cloud gateway + local DSH worker' -Force | Out-Null
Get-ScheduledTask -TaskName 'qq-digital-life-worker' | Select-Object TaskName, State
