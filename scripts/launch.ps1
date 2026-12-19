# One-command launcher for JARVIS.
# Performs any missing first-time setup (venv, dependencies, Playwright
# Chromium, Vosk model, .env, Ollama server), then starts the app.
# Each step is skipped when already done, so normal launches are instant.
# Pass -Setup to force the dependency steps to re-run.
#
# Big downloads are NOT done here: JARVIS itself fetches the local image
# runtime (CUDA PyTorch + SDXL-Turbo, ~10 GB) and any missing Ollama model in
# the background after it starts, with progress bars on the dashboard.
#
# JARVIS can change its own code ("change your code so that ..."). This script
# restarts it to load a change, and undoes the change if JARVIS then crashes
# on startup. Pass -Undo to undo JARVIS's latest code change before starting.
param([switch]$Setup, [switch]$Undo)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Write-Step($msg) { Write-Host "[jarvis] $msg" -ForegroundColor Cyan }

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
$stampDir = Join-Path $root ".venv\.jarvis-setup"

# 1. Virtual environment
if (-not (Test-Path $venvPython)) {
    Write-Step "Creating virtual environment..."
    if (Get-Command py -ErrorAction SilentlyContinue) { & py -3 -m venv .venv }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { & python -m venv .venv }
    else { throw "Python 3 not found. Install it from https://www.python.org/downloads/ and re-run." }
    if ($LASTEXITCODE -ne 0) { throw "Failed to create the virtual environment." }
}
New-Item -ItemType Directory -Force -Path $stampDir | Out-Null

# 2. Python dependencies (re-installed whenever requirements.txt changes;
#    checked again on every restart, since a code change can add one)
function Install-Requirements([switch]$Force) {
    $reqHash = (Get-FileHash requirements.txt -Algorithm SHA256).Hash
    $reqStamp = Join-Path $stampDir "requirements.sha256"
    $oldHash = if (Test-Path $reqStamp) { (Get-Content $reqStamp -Raw).Trim() } else { "" }
    if ($Force -or $oldHash -ne $reqHash) {
        Write-Step "Installing Python dependencies..."
        & $venvPython -m pip install --upgrade pip --quiet
        & $venvPython -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
        Set-Content -Path $reqStamp -Value $reqHash -Encoding ascii
    }
}
Install-Requirements -Force:$Setup

# 3. Playwright Chromium (browser control)
$pwStamp = Join-Path $stampDir "playwright"
if ($Setup -or -not (Test-Path $pwStamp)) {
    Write-Step "Installing Playwright Chromium..."
    & $venvPython -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Playwright install failed." }
    New-Item -ItemType File -Force -Path $pwStamp | Out-Null
}

# 4. Offline speech model (Vosk)
$modelsDir = Join-Path $root "jarvis\models"
$voskName = "vosk-model-small-en-us-0.15"
if (-not $env:JARVIS_VOSK_MODEL_PATH -and -not (Test-Path (Join-Path $modelsDir $voskName))) {
    Write-Step "Downloading Vosk speech model (~40 MB)..."
    New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
    $zip = Join-Path $modelsDir "$voskName.zip"
    $ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest far faster
    Invoke-WebRequest -Uri "https://alphacephei.com/vosk/models/$voskName.zip" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $modelsDir -Force
    Remove-Item $zip
}

# 5. Configuration
if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Write-Step "Creating .env from .env.example..."
    Copy-Item .env.example .env
}

# 6. Ollama (local brain) — start the server if installed but not running
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    $ollamaUp = $true
    try { Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 2 | Out-Null }
    catch { $ollamaUp = $false }
    if (-not $ollamaUp) {
        Write-Step "Starting Ollama..."
        Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
    }
} else {
    Write-Step "Ollama not found - local models will be unavailable (cloud brains still work)."
}

# 7. Launch. JARVIS exits with code 75 (and leaves restart.flag) to be started
#    again after changing its own code. If it crashes before a new code change
#    has proven itself, jarvis\self_edit.py undoes that change and JARVIS
#    starts again with the old code. (self_edit.py runs with -I so nothing in
#    the jarvis folder can shadow the modules it uses.)
$env:JARVIS_LAUNCHER = "1"
$selfEdit = Join-Path $root "jarvis\self_edit.py"
$restartFlag = Join-Path $root "jarvis_data\self_edit\restart.flag"
if ($Undo) { & $venvPython -I $selfEdit undo }
Write-Step "Starting JARVIS..."
while ($true) {
    Remove-Item $restartFlag -ErrorAction SilentlyContinue
    & $venvPython -I $selfEdit launching
    & $venvPython -m jarvis.main
    $code = $LASTEXITCODE
    if ($code -eq 75 -or (Test-Path $restartFlag)) {
        Write-Step "Restarting JARVIS..."
        Install-Requirements
        continue
    }
    if ($code -ne 0) {
        & $venvPython -I $selfEdit recover
        if ($LASTEXITCODE -eq 0) {
            Write-Step "Starting JARVIS again with its previous code..."
            continue
        }
    }
    exit $code
}
