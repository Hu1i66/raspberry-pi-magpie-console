$ErrorActionPreference = 'Stop'
$base = 'E:\Apps\Magpie\jz-dashboard'
$python = (Get-Command pythonw.exe).Source
$action = New-ScheduledTaskAction -Execute $python -Argument ('"'+(Join-Path $base 'push_windows.py')+'"') -WorkingDirectory $base
$when = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName 'JZ07U-Magpie-Usage' -Description 'Sync workstation usage metadata and its durable cursor to the private Pi dashboard.' -Action $action -Trigger $when -Settings $settings -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -Force | Out-Null

$liveAction = New-ScheduledTaskAction -Execute $python -Argument ('"'+(Join-Path $base 'push_windows.py')+'" --live') -WorkingDirectory $base
$liveSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName 'JZ07U-Magpie-Routes' -Description 'Forward live named workstation route summaries to the Pi.' -Action $liveAction -Trigger $when -Settings $liveSettings -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -Force | Out-Null
Start-ScheduledTask -TaskName 'JZ07U-Magpie-Routes'
