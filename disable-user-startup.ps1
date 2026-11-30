$ErrorActionPreference='Stop'
Unregister-ScheduledTask -TaskName 'SCAIL Studio Companion (current user)' -Confirm:$false -ErrorAction SilentlyContinue
Write-Output 'Removed the SCAIL Studio current-user startup task, if present.'
