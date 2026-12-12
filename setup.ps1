[CmdletBinding()]
param(
    [string]$Wan2GPPath,
    [string]$ComfyUIPath,
    [string]$DataPath,
    [switch]$Auto,
    [switch]$DetectOnly,
    [switch]$NoStart,
    [switch]$NoStartup
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$configPath = Join-Path $repoRoot 'pc\runtime-config.json'
$localData = Join-Path $repoRoot 'local-data'
$saved = @{}
if (Test-Path -LiteralPath $configPath) {
    # Keep compatibility with Windows PowerShell 5.1, which ships on supported PCs.
    try { $saved = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json }
    catch { throw "Existing runtime config is invalid at $configPath. Preserve it and repair the JSON before setup: $_" }
}

function Add-Candidate([System.Collections.Generic.List[string]]$list, [string]$path) {
    if ([string]::IsNullOrWhiteSpace($path)) { return }
    $path = [Environment]::ExpandEnvironmentVariables($path.Trim().Trim('"'))
    if (Test-Path -LiteralPath $path -PathType Leaf) { $path = Split-Path -Parent $path }
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { return }
    $full = [IO.Path]::GetFullPath($path).TrimEnd('\')
    if (-not $list.Contains($full)) { $list.Add($full) }
}

function Resolve-WanRoot([string]$inputPath) {
    if ([string]::IsNullOrWhiteSpace($inputPath)) { return $null }
    $inputPath = [Environment]::ExpandEnvironmentVariables($inputPath.Trim().Trim('"'))
    if (-not (Test-Path -LiteralPath $inputPath)) { return $null }
    $item = Get-Item -LiteralPath $inputPath
    $start = if ($item.PSIsContainer) { $item.FullName } else { $item.DirectoryName }
    $candidate = $start
    for ($i=0; $i -lt 4 -and $candidate; $i++) {
        if ((Test-Path -LiteralPath (Join-Path $candidate 'wgp.py')) -and
            (Test-Path -LiteralPath (Join-Path $candidate 'shared\api.py'))) { return [IO.Path]::GetFullPath($candidate) }
        $parent = Split-Path -Parent $candidate
        if (-not $parent -or $parent -eq $candidate) { break }
        $candidate = $parent
    }
    return $null
}

function Resolve-ComfyRoot([string]$inputPath) {
    if ([string]::IsNullOrWhiteSpace($inputPath)) { return $null }
    $inputPath = [Environment]::ExpandEnvironmentVariables($inputPath.Trim().Trim('"'))
    if (-not (Test-Path -LiteralPath $inputPath)) { return $null }
    $item = Get-Item -LiteralPath $inputPath
    if (-not $item.PSIsContainer) { return [IO.Path]::GetFullPath($item.DirectoryName) }
    return [IO.Path]::GetFullPath($item.FullName)
}

function Find-WanPython([string]$root, [string]$preferred) {
    $candidates = @($preferred, (Join-Path $root 'venv\Scripts\python.exe'),
        (Join-Path $root '.venv\Scripts\python.exe'), (Join-Path $root 'python_embeded\python.exe'))
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) { return [IO.Path]::GetFullPath($candidate) }
    }
    return $null
}

function Select-UniquePath([string]$label, [string]$parameterName, [string[]]$options) {
    $options = @($options | Where-Object { $_ } | Select-Object -Unique)
    if ($options.Count -eq 1) { return $options[0] }
    if ($options.Count -eq 0) { return $null }
    if ($Auto) { throw "Found multiple $label installations. Re-run with -$parameterName pointing to the intended install: $($options -join '; ')" }
    Write-Host "Found these $label installations:"
    for ($i=0; $i -lt $options.Count; $i++) { Write-Host "[$($i+1)] $($options[$i])" }
    $choice = Read-Host "Choose 1-$($options.Count), or enter another path"
    $number = 0
    if ([int]::TryParse($choice,[ref]$number) -and $number -ge 1 -and $number -le $options.Count) { return $options[$number-1] }
    return $choice
}

$drives = @(Get-PSDrive -PSProvider FileSystem | ForEach-Object { $_.Root })
$wanCandidates = [System.Collections.Generic.List[string]]::new()
foreach ($candidate in @($Wan2GPPath,$env:SCAIL_WAN2GP_ROOT,$env:WAN2GP_ROOT,$saved.wan2gpRoot,
    (Join-Path (Split-Path -Parent $repoRoot) 'Wan2GP'),(Join-Path $repoRoot 'Wan2GP'),
    (Join-Path $env:USERPROFILE 'Wan2GP'),(Join-Path $env:ProgramFiles 'Wan2GP'))) {
    $root = Resolve-WanRoot ([string]$candidate)
    if ($root) { Add-Candidate $wanCandidates $root }
}
foreach ($drive in $drives) { $root = Resolve-WanRoot (Join-Path $drive 'Wan2GP'); if ($root) { Add-Candidate $wanCandidates $root } }

$comfyCandidates = [System.Collections.Generic.List[string]]::new()
foreach ($candidate in @($ComfyUIPath,$env:SCAIL_COMFYUI_ROOT,$env:COMFYUI_ROOT,$saved.comfyUiRoot,$saved.comfyUiExecutable,
    (Join-Path (Split-Path -Parent $repoRoot) 'ComfyUI'),(Join-Path $env:USERPROFILE 'ComfyUI'))) {
    $root = Resolve-ComfyRoot ([string]$candidate)
    if ($root -and ((Test-Path -LiteralPath (Join-Path $root 'ComfyUI.exe')) -or (Test-Path -LiteralPath (Join-Path $root 'main.py')))) { Add-Candidate $comfyCandidates $root }
}
foreach ($drive in $drives) {
    foreach ($leaf in @('ComfyUI','ComfyUI_windows_portable')) {
        $root = Resolve-ComfyRoot (Join-Path $drive $leaf)
        if ($root -and ((Test-Path -LiteralPath (Join-Path $root 'ComfyUI.exe')) -or (Test-Path -LiteralPath (Join-Path $root 'main.py')))) { Add-Candidate $comfyCandidates $root }
    }
}

if ($DetectOnly) {
    Write-Host 'Detected runtimes (no files changed):'
    if ($wanCandidates.Count) { $wanCandidates | ForEach-Object { Write-Host "Wan2GP: $_" } } else { Write-Host 'Wan2GP: not found' }
    if ($comfyCandidates.Count) { $comfyCandidates | ForEach-Object { Write-Host "ComfyUI (optional link): $_" } } else { Write-Host 'ComfyUI: not found (optional)' }
    Write-Host 'SCAIL generation needs Wan2GP. ComfyUI is recorded as an optional local install; it is not a substitute engine.'
    exit 0
}

$wanRoot = Select-UniquePath 'Wan2GP' 'Wan2GPPath' $wanCandidates.ToArray()
while (-not $wanRoot) {
    if ($Auto) { throw "Wan2GP was not found. Install Wan2GP first or re-run with -Wan2GPPath 'D:\path\to\wan2gp.exe' (or its install folder). Setup does not download models or create a second Python environment." }
    $answer = Read-Host 'Paste the path to wan2gp.exe, wgp.py, or the Wan2GP install folder'
    $wanRoot = Resolve-WanRoot $answer
    if (-not $wanRoot) { Write-Warning 'That path does not contain Wan2GP source (wgp.py and shared\api.py). Try the installation folder that contains the source files.' }
}
$wanRoot = Resolve-WanRoot ([string]$wanRoot)
if (-not $wanRoot) { throw 'The selected path is not a Wan2GP source folder. Select wan2gp.exe, wgp.py, or the folder containing wgp.py and shared\api.py.' }
$preferredPython = [string]$saved.wan2gpPython
$python = Find-WanPython $wanRoot $preferredPython
if (-not $python) { throw "Wan2GP source was found at $wanRoot, but its existing Python was not. SCAIL reuses Wan2GP's venv and will not make a new one." }

$comfyRoot = Select-UniquePath 'ComfyUI' 'ComfyUIPath' $comfyCandidates.ToArray()
if (-not $comfyRoot -and -not $Auto) {
    $answer = Read-Host 'Optional: paste a path to ComfyUI.exe or its install folder, or press Enter to skip'
    if ($answer) {
        $comfyRoot = Resolve-ComfyRoot $answer
        if ($comfyRoot -and -not ((Test-Path -LiteralPath (Join-Path $comfyRoot 'ComfyUI.exe')) -or (Test-Path -LiteralPath (Join-Path $comfyRoot 'main.py')))) {
            throw "ComfyUI was not recognized at $comfyRoot (expected ComfyUI.exe or main.py)."
        }
    }
}
$comfyRoot = Resolve-ComfyRoot ([string]$comfyRoot)
$comfyExe = if ($comfyRoot -and (Test-Path -LiteralPath (Join-Path $comfyRoot 'ComfyUI.exe'))) { Join-Path $comfyRoot 'ComfyUI.exe' } else { '' }

$dataRoot = $DataPath
if (-not $dataRoot) { $dataRoot = [string]$saved.dataRoot }
if (-not $dataRoot) { $dataRoot = $env:SCAIL_DATA_ROOT }
if (-not $dataRoot) {
    foreach ($drive in $drives) {
        $candidate = Join-Path $drive 'APks\SCAILStudio'
        if (Test-Path -LiteralPath (Join-Path $candidate 'studio.sqlite3')) { $dataRoot=$candidate; break }
    }
}
if (-not $dataRoot) { $dataRoot = $localData }
$dataRoot = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($dataRoot))

$ffmpeg = [string]$saved.ffmpeg
if ($env:SCAIL_FFMPEG) { $ffmpeg=$env:SCAIL_FFMPEG }
if (-not $ffmpeg) {
    foreach ($candidate in @((Join-Path $wanRoot 'ffmpeg_bins\ffmpeg.exe'),(Join-Path $wanRoot 'ffmpeg.exe'))) {
        if (Test-Path -LiteralPath $candidate) { $ffmpeg=$candidate; break }
    }
}
if (-not $ffmpeg) {
    $command = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($command) { $ffmpeg=$command.Source }
}
if (-not $ffmpeg) {
    foreach ($drive in $drives) { $candidate=Join-Path $drive 'FaceForge\ffmpeg\bin\ffmpeg.exe'; if (Test-Path -LiteralPath $candidate) { $ffmpeg=$candidate; break } }
}
$ffprobe = [string]$saved.ffprobe
if ($env:SCAIL_FFPROBE) { $ffprobe=$env:SCAIL_FFPROBE }
if (-not $ffprobe -and $ffmpeg) { $sibling=Join-Path (Split-Path -Parent $ffmpeg) 'ffprobe.exe'; if (Test-Path -LiteralPath $sibling) { $ffprobe=$sibling } }
if (-not $ffprobe) { $command=Get-Command ffprobe.exe -ErrorAction SilentlyContinue; if ($command) { $ffprobe=$command.Source } }
if (-not $ffmpeg -or -not $ffprobe) { throw 'FFmpeg and ffprobe are required. Install them once or add their existing bin directory to PATH; SCAIL does not bundle duplicate copies.' }

$check = @'
import importlib.util, json
modules = ["fastapi", "uvicorn", "pydantic", "numpy", "cv2", "PIL", "psutil", "cryptography", "torch", "multipart"]
print(json.dumps({"missing": [name for name in modules if importlib.util.find_spec(name) is None]}))
'@
$tempRoot = Join-Path $dataRoot 'temp'
New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
$checkPath = Join-Path $tempRoot ("scail-dependency-check-$([guid]::NewGuid().ToString('N')).py")
[IO.File]::WriteAllText($checkPath,$check,(New-Object System.Text.UTF8Encoding($false)))
try { $missingRaw = & $python $checkPath }
finally { Remove-Item -LiteralPath $checkPath -Force -ErrorAction SilentlyContinue }
if ($LASTEXITCODE -ne 0) { throw "Cannot inspect Wan2GP dependencies with $python" }
$missing = @((($missingRaw | ConvertFrom-Json).missing))
if ($missing.Count) {
    $smallPackages = @{
        fastapi='fastapi==0.142.2'; uvicorn='uvicorn==0.54.0'; pydantic='pydantic==2.11.10';
        numpy='numpy==2.1.2'; cv2='opencv-python==5.0.0.93'; PIL='Pillow==11.3.0';
        psutil='psutil==7.2.2'; cryptography='cryptography==50.0.2'; multipart='python-multipart==0.0.32'
    }
    if ($missing -contains 'torch') { throw 'Wan2GP Python is missing PyTorch. Setup will not download or replace the GPU framework; repair or install the official Wan2GP runtime first.' }
    $packages = @($missing | ForEach-Object { if ($smallPackages.ContainsKey($_)) { $smallPackages[$_] } else { throw "No minimal dependency pin exists for missing module $_" } })
    Write-Host "Installing only missing companion packages into the existing Wan2GP Python (no dependencies upgraded): $($packages -join ', ')"
    & $python -m pip install --disable-pip-version-check --no-deps @packages
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the missing companion-only packages. Existing Wan2GP/model assets were not changed.' }
    [IO.File]::WriteAllText($checkPath,$check,(New-Object System.Text.UTF8Encoding($false)))
    try { $missingRaw = & $python $checkPath }
    finally { Remove-Item -LiteralPath $checkPath -Force -ErrorAction SilentlyContinue }
    $remaining = @((($missingRaw | ConvertFrom-Json).missing))
    if ($LASTEXITCODE -ne 0 -or $remaining.Count) { throw "Companion dependency check still fails after installing missing packages only: $($remaining -join ', ')" }
}

$ffprobe = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($ffprobe))
$ffmpeg = [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($ffmpeg))
foreach ($tool in @($ffmpeg,$ffprobe)) {
    if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) { throw "Configured media tool is missing: $tool" }
}

$gpuLease = [string]$saved.gpuLeasePath
if ($env:SCAIL_GPU_LEASE_PATH) { $gpuLease=$env:SCAIL_GPU_LEASE_PATH }
if (-not $gpuLease) { $gpuLease = Join-Path $dataRoot 'gpu_exclusive.lock' }
$faceForgeRoot = [string]$saved.faceForgeBridgeRoot
$faceForgeModels = [string]$saved.faceForgeModels
if ($env:SCAIL_FACEFORGE_BRIDGE_ROOT) { $faceForgeRoot=$env:SCAIL_FACEFORGE_BRIDGE_ROOT }
if ($env:SCAIL_FACEFORGE_MODELS) { $faceForgeModels=$env:SCAIL_FACEFORGE_MODELS }
if (-not $faceForgeRoot) { foreach ($drive in $drives) { $candidate=Join-Path $drive 'FaceForgeBridge'; if (Test-Path -LiteralPath (Join-Path $candidate 'server.py')) { $faceForgeRoot=$candidate; break } } }
if (-not $faceForgeModels) { foreach ($drive in $drives) { $candidate=Join-Path $drive 'FaceForge\models\reactor\faces'; if (Test-Path -LiteralPath $candidate) { $faceForgeModels=$candidate; break } } }
$upscaleRoot = [string]$saved.upscaleRoot
if ($env:SCAIL_UPSCALE_ROOT) { $upscaleRoot=$env:SCAIL_UPSCALE_ROOT }
$upscaleWorker = [string]$saved.upscaleWorker
if ($env:SCAIL_UPSCALE_WORKER) { $upscaleWorker=$env:SCAIL_UPSCALE_WORKER }
if (-not $upscaleWorker -and $faceForgeRoot -and (Test-Path -LiteralPath (Join-Path $faceForgeRoot 'worker_upscale_video.py'))) { $upscaleWorker=Join-Path $faceForgeRoot 'worker_upscale_video.py' }
$port = 8766
if ($saved.companionPort) { $port=[int]$saved.companionPort }
$config = [ordered]@{
    schemaVersion=1; studioRoot=$repoRoot; dataRoot=$dataRoot
    wan2gpRoot=$wanRoot; wan2gpPython=$python
    comfyUiRoot=if($comfyRoot){$comfyRoot}else{''}; comfyUiExecutable=if($comfyExe){$comfyExe}else{''}
    ffmpeg=$ffmpeg; ffprobe=$ffprobe; faceForgeUrl=if($saved.faceForgeUrl){$saved.faceForgeUrl}else{'http://127.0.0.1:8777'}
    faceForgeBridgeRoot=if($faceForgeRoot){$faceForgeRoot}else{''}; faceForgePrivateScans=if($faceForgeRoot){Join-Path $faceForgeRoot 'private-face-scans'}else{''}
    faceForgeModels=if($faceForgeModels){$faceForgeModels}else{''}
    upscaleRoot=if($upscaleRoot){$upscaleRoot}else{''}; upscalePython=if($upscaleRoot){Join-Path $upscaleRoot 'venv\Scripts\python.exe'}else{''}
    upscaleWorker=if($upscaleWorker){$upscaleWorker}else{''}; gpuLeasePath=$gpuLease; companionPort=$port; tailnetUrl=[string]$saved.tailnetUrl
}
New-Item -ItemType Directory -Path $dataRoot,(Join-Path $dataRoot 'temp') -Force | Out-Null
$json = $config | ConvertTo-Json -Depth 8
[IO.File]::WriteAllText($configPath,$json,(New-Object System.Text.UTF8Encoding($false)))
Write-Host "Linked Wan2GP: $wanRoot"
Write-Host "Reusing Python: $python"
if ($comfyRoot) { Write-Host "Linked optional ComfyUI install: $comfyRoot" }
Write-Host "SCAIL output/data folder: $dataRoot"
Write-Host 'No Python environment or model weights were created or downloaded.'

if (-not $NoStart) {
    $restartDeferred = $false
    $mustObserveNewProcess = $false
    $previousProcessId = 0
    $health = $null
    $tokenPath = Join-Path $repoRoot 'pairing-token.txt'
    if (Test-Path -LiteralPath $tokenPath) {
        try {
            $token=(Get-Content -LiteralPath $tokenPath -Raw).Trim()
            $health=Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -Headers @{'X-Scail-Token'=$token} -TimeoutSec 3
        } catch {}
    }
    if ($health) {
        $active = [bool]$health.gpuBusy -or ([int]$health.queuedJobs -gt 0)
        if ($active) {
            $restartDeferred = $true
            Write-Warning 'SCAIL is already running jobs. Config was saved, but setup did not restart or disrupt them; restart after the queue is idle.'
        } else {
            try {
                $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($listener) { $previousProcessId = [int]$listener.OwningProcess }
                Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$port/api/v1/control/restart" -Headers @{'X-Scail-Token'=$token} -TimeoutSec 5 | Out-Null
                $mustObserveNewProcess = $previousProcessId -gt 0
                Start-Sleep -Seconds 2
            } catch { Write-Warning "Could not reload the running companion with the new paths: $_" }
        }
    } else {
        $launcher = Join-Path $repoRoot 'run.bat'
        Start-Process -FilePath $env:ComSpec -ArgumentList @('/c',"`"$launcher`"") -WorkingDirectory $repoRoot -WindowStyle Hidden | Out-Null
    }
    $deadline=(Get-Date).AddSeconds(45)
    $healthy=$false
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        if (-not (Test-Path -LiteralPath $tokenPath)) { continue }
        try {
            $token=(Get-Content -LiteralPath $tokenPath -Raw).Trim()
            $portPath=Join-Path $repoRoot 'companion-port.txt'
            if (Test-Path -LiteralPath $portPath) { $port=[int](Get-Content -LiteralPath $portPath -Raw).Trim() }
            $health=Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -Headers @{'X-Scail-Token'=$token} -TimeoutSec 3
            $newProcessObserved = -not $mustObserveNewProcess -or ([int]$health.processId -gt 0 -and [int]$health.processId -ne $previousProcessId)
            if ($health.ok -and $health.wan2gp -and $newProcessObserved) { $healthy=$true; break }
        } catch {}
    }
    if (-not $healthy) { throw 'The companion did not become healthy as a new process after configuration reload. Config is saved; inspect the console with run.bat for the startup error.' }
    if ($restartDeferred) {
        Write-Warning 'The running companion is still healthy, but it has not loaded the new paths yet. Once its queue is idle, run install.bat again to activate this configuration.'
    } else { Write-Host "SCAIL companion is healthy on port $port with the saved runtime configuration." }

    if (-not $NoStartup) {
        try { & (Join-Path $repoRoot 'enable-user-startup.ps1'); Write-Host 'Automatic start at this user logon is enabled.' }
        catch { Write-Warning "Could not enable current-user startup: $_" }
    }
    $tailscale = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    if (-not $restartDeferred -and $tailscale) {
        $tailStatus = & $tailscale.Source status --json 2>$null | ConvertFrom-Json
        if ($tailStatus.Self.Online) {
            try {
                & (Join-Path $repoRoot 'serve-tailscale.ps1')
                Write-Host 'Phone access is ready over the private Tailnet. Use the HTTPS URL above and the pairing token file below.'
            } catch { Write-Warning "Tailnet forwarding was not changed: $_. Local Wi-Fi access may still work." }
        } else { Write-Host 'Tailscale is installed but not connected. Sign in to Tailscale, then run serve-tailscale.ps1.' }
    } elseif (-not $restartDeferred) { Write-Host 'Tailscale is not installed; phone access is limited to the same Wi-Fi network until Tailscale is installed.' }
    Write-Host "Pairing token file: $tokenPath"
    $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' -and $_.InterfaceAlias -notmatch 'Tailscale' } | Select-Object -ExpandProperty IPAddress -Unique)
    foreach ($address in $addresses) { Write-Host "Local Wi-Fi companion URL (if firewall permits): http://${address}:$port" }
}

Write-Host 'SCAIL setup complete. Wan2GP is the SCAIL generation engine; linked ComfyUI is optional and is not started, to avoid surprise GPU contention.'
