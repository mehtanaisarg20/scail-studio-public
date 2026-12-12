param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$tailscale = 'C:\Program Files\Tailscale\tailscale.exe'
if (-not (Test-Path -LiteralPath $tailscale)) { $tailscale = (Get-Command tailscale.exe -ErrorAction Stop).Source }
if ($Remove) {
    & $tailscale serve --https=8443 off
    exit $LASTEXITCODE
}
$portPath = Join-Path $repoRoot 'companion-port.txt'
if (-not (Test-Path -LiteralPath $portPath)) { throw 'Start the companion once first so its actual local port is recorded.' }
$port = [int](Get-Content -LiteralPath $portPath -Raw).Trim()
$tokenPath = Join-Path $repoRoot 'pairing-token.txt'
if (-not (Test-Path -LiteralPath $tokenPath)) { throw 'SCAIL Studio pairing token is missing.' }
$headers = @{'X-Scail-Token'=(Get-Content -LiteralPath $tokenPath -Raw).Trim()}
$health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -Headers $headers -TimeoutSec 5
if ($health.service -ne 'SCAIL Studio Companion') { throw "Port $port is not the SCAIL Studio companion; no Serve mapping was changed." }

$current = (& $tailscale serve status 2>&1 | Out-String)
$port8443 = $false
$mappedPort = $null
$inside8443 = $false
foreach ($line in ($current -split "`r?`n")) {
    if ($line -match '^https://[^\s:]+(?::(\d+))?') {
        $inside8443 = ($Matches[1] -eq '8443')
        if ($inside8443) { $port8443 = $true }
        continue
    }
    if ($inside8443 -and $line -match '^\s*\|--\s*/\s+proxy\s+http://127\.0\.0\.1:(\d+)') {
        $mappedPort = [int]$Matches[1]
        break
    }
}
if ($port8443 -and -not $mappedPort) { throw 'Tailscale HTTPS 8443 already has a handler that SCAIL could not identify; preserving the existing route.' }
if ($port8443 -and $mappedPort -and $mappedPort -ne $port) {
    throw "Tailscale HTTPS 8443 is already serving port $mappedPort. SCAIL did not replace that existing route."
}
if (-not ($port8443 -and $mappedPort -eq $port)) {
    & $tailscale serve --bg --https=8443 "http://127.0.0.1:$port"
    if ($LASTEXITCODE -ne 0) { throw 'Tailscale Serve could not add the private HTTPS 8443 endpoint.' }
}

$tailnetUrl = ''
try {
    $status = (& $tailscale status --json | ConvertFrom-Json)
    $dnsName = ([string]$status.Self.DNSName).TrimEnd('.')
    if ($dnsName) { $tailnetUrl = "https://$($dnsName):8443" }
} catch {}
if ($tailnetUrl) {
    $configPath = Join-Path $repoRoot 'pc\runtime-config.json'
    if (Test-Path -LiteralPath $configPath) {
        $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
        $config.tailnetUrl = $tailnetUrl
        $json = $config | ConvertTo-Json -Depth 8
        [IO.File]::WriteAllText($configPath,$json,(New-Object System.Text.UTF8Encoding($false)))
    }
}
& $tailscale serve status
if ($tailnetUrl) { Write-Output "Mobile companion URL: $tailnetUrl" }
Write-Output "Pairing token file: $(Join-Path $repoRoot 'pairing-token.txt')"
