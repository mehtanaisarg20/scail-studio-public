param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$tailscale = 'C:\Program Files\Tailscale\tailscale.exe'
if (-not (Test-Path -LiteralPath $tailscale)) { $tailscale = (Get-Command tailscale.exe -ErrorAction Stop).Source }
if ($Remove) {
    & $tailscale serve --https=8443 off
    exit $LASTEXITCODE
}
$portPath='G:\SCAILStudio\companion-port.txt'
if (-not (Test-Path -LiteralPath $portPath)) { throw 'Start the companion once first so its actual local port is recorded.' }
$port=[int](Get-Content -LiteralPath $portPath -Raw).Trim()
$tokenPath='G:\SCAILStudio\pairing-token.txt'
if (-not (Test-Path -LiteralPath $tokenPath)) { throw 'SCAIL Studio pairing token is missing.' }
$headers=@{'X-Scail-Token'=(Get-Content -LiteralPath $tokenPath -Raw).Trim()}
$health=Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -Headers $headers -TimeoutSec 5
if ($health.service -ne 'SCAIL Studio Companion') { throw "Port $port is not the SCAIL Studio companion; no Serve mapping was changed." }
& $tailscale serve --bg --https=8443 "http://127.0.0.1:$port"
if ($LASTEXITCODE -ne 0) { throw 'Tailscale Serve could not add the HTTPS 8443 endpoint. Existing HTTPS 443 was not modified.' }
& $tailscale serve status
