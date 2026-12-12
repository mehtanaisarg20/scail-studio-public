$ErrorActionPreference='Stop'
$repoRoot=(Resolve-Path -LiteralPath $PSScriptRoot).Path
$taskName='SCAIL Studio Companion (current user)'
$action=New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$repoRoot\run.bat`"" -WorkingDirectory $repoRoot
$trigger=New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Days 7) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Description 'Starts the private SCAIL Studio PC companion at user logon.' -Force | Out-Null
Write-Output "Enabled current-user startup task: $taskName"
