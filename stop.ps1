$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$portPath = Join-Path $repoRoot 'companion-port.txt'
if (-not (Test-Path -LiteralPath $portPath)) { Write-Output 'No companion port record. Nothing stopped.'; exit 0 }
$port = [int](Get-Content -LiteralPath $portPath -Raw).Trim()
$listeners = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
if (-not $listeners) { Write-Output 'Companion is not listening.'; exit 0 }
$owned = $false
foreach ($listener in $listeners) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
    $entryPoint = [regex]::Escape((Join-Path $repoRoot 'pc\run.py'))
    if ($process -and $process.CommandLine -match $entryPoint) { $owned = $true }
}
if (-not $owned) { throw "Port $port is owned by another application; refusing to stop it." }
$tokenPath = Join-Path $repoRoot 'pairing-token.txt'
if (-not (Test-Path -LiteralPath $tokenPath)) { throw 'Pairing token missing; use the project process manager to stop this service safely.' }
$headers = @{'X-Scail-Token'=(Get-Content -LiteralPath $tokenPath -Raw).Trim()}
$response = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$port/api/v1/control/stop" -Headers $headers -TimeoutSec 5
$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 300
    $remaining = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
} while ($remaining -and (Get-Date) -lt $deadline)
if ($remaining) { throw 'Graceful stop was requested but the companion still owns its port.' }
Write-Output 'Stopped the idle SCAIL Studio companion gracefully.'
