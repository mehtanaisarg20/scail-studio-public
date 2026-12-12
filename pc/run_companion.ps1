$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$configPath = Join-Path $PSScriptRoot 'runtime-config.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    throw "SCAIL is not configured yet. Run '$repoRoot\install.bat' and choose your existing Wan2GP install."
}
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$wanRoot = [IO.Path]::GetFullPath([string]$config.wan2gpRoot)
$python = [IO.Path]::GetFullPath([string]$config.wan2gpPython)
$dataRoot = [IO.Path]::GetFullPath([string]$config.dataRoot)
if (-not (Test-Path -LiteralPath (Join-Path $wanRoot 'wgp.py')) -or
    -not (Test-Path -LiteralPath (Join-Path $wanRoot 'shared\api.py'))) {
    throw "Selected Wan2GP source is missing or moved: $wanRoot. Re-run install.bat to relink it."
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Selected Wan2GP Python is missing: $python. Re-run install.bat; SCAIL will not create a duplicate environment."
}
New-Item -ItemType Directory -Path (Join-Path $dataRoot 'temp') -Force | Out-Null
$env:SCAIL_STUDIO_ROOT = $repoRoot
$env:SCAIL_DATA_ROOT = $dataRoot
$env:SCAIL_WAN2GP_ROOT = $wanRoot
$env:SCAIL_WAN2GP_PYTHON = $python
$port = 8766
if ($config.companionPort) { $port = [int]$config.companionPort }
$env:SCAIL_STUDIO_PORT = [string]$port
$env:PYTHONUTF8 = '1'
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONPATH = "$repoRoot;$repoRoot\pc;$wanRoot;$env:PYTHONPATH"
$env:TEMP = Join-Path $dataRoot 'temp'
$env:TMP = $env:TEMP
if ($config.comfyUiRoot) { $env:SCAIL_COMFYUI_ROOT = [string]$config.comfyUiRoot }
if ($config.comfyUiExecutable) { $env:SCAIL_COMFYUI_EXE = [string]$config.comfyUiExecutable }
if ($config.ffmpeg) { $env:SCAIL_FFMPEG = [string]$config.ffmpeg }
if ($config.ffprobe) { $env:SCAIL_FFPROBE = [string]$config.ffprobe }
if ($config.faceForgeBridgeRoot) { $env:SCAIL_FACEFORGE_BRIDGE_ROOT = [string]$config.faceForgeBridgeRoot }
if ($config.faceForgeModels) { $env:SCAIL_FACEFORGE_MODELS = [string]$config.faceForgeModels }
if ($config.upscaleRoot) { $env:SCAIL_UPSCALE_ROOT = [string]$config.upscaleRoot }
if ($config.upscaleWorker) { $env:SCAIL_UPSCALE_WORKER = [string]$config.upscaleWorker }
if ($config.gpuLeasePath) { $env:SCAIL_GPU_LEASE_PATH = [string]$config.gpuLeasePath }
if ($config.tailnetUrl) { $env:SCAIL_TAILNET_URL = [string]$config.tailnetUrl }
& $python (Join-Path $repoRoot 'pc\run.py')
exit $LASTEXITCODE
