#Requires -Version 5.1
# JClarity - Windows installer: Python venv + dependencies + Slang (slangc) + FFmpeg + self-check.
# All messages are ASCII on purpose (works in any console code page).
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is MUCH faster without the progress bar (PS 5.1)
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "    [OK] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "    [!] $msg" -ForegroundColor Yellow }

# ---------------------------------------------------------------------------------------------
# 1. Python 3.10+
# ---------------------------------------------------------------------------------------------
Write-Step "Checking Python 3.10+"
$PythonExe = $null
$PythonArgs = @()

function Test-PythonVersion($exe, $exeArgs) {
    try {
        $out = & $exe @exeArgs --version 2>$null
        if ($out -match "Python (\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 10)) { return $out }
        }
    } catch {}
    return $null
}

if (Get-Command py -ErrorAction SilentlyContinue) {
    $v = Test-PythonVersion "py" @("-3")
    if ($v) { $PythonExe = "py"; $PythonArgs = @("-3"); Write-Ok "Found $v (py -3)" }
}
if (-not $PythonExe) {
    foreach ($cand in @("python", "python3")) {
        if (Get-Command $cand -ErrorAction SilentlyContinue) {
            $v = Test-PythonVersion $cand @()
            if ($v) { $PythonExe = $cand; Write-Ok "Found $v ($cand)"; break }
        }
    }
}
if (-not $PythonExe) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Warn "Python 3.10+ not found. Installing Python 3.12 via winget..."
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
        if (Get-Command py -ErrorAction SilentlyContinue) { $PythonExe = "py"; $PythonArgs = @("-3") } else { $PythonExe = "python" }
    } else {
        throw "Python 3.10+ not found. Please install Python from https://www.python.org/downloads/ and re-run."
    }
}

# ---------------------------------------------------------------------------------------------
# 2. Virtual environment + Python packages
# ---------------------------------------------------------------------------------------------
Write-Step "Creating .venv and installing Python dependencies (this can take a few minutes)"
$VenvPython = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    & $PythonExe @PythonArgs -m venv ".venv"
    if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv" }
    Write-Ok "Created .venv"
} else {
    Write-Ok "Using existing .venv"
}
& $VenvPython -m pip install --upgrade pip
& $VenvPython -m pip install -e ".[dev]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
Write-Ok "Python dependencies installed (incl. MCP SDK)"

function Find-Tool($name) {
    # asks JClarity's own locator (PATH, .tools, WinGet folders, imageio-ffmpeg)
    $code = "from jclarity.tools_locator import find_$name; print(find_$name() or '')"
    try { return (& $VenvPython -c $code 2>$null | Select-Object -First 1) } catch { return "" }
}

# ---------------------------------------------------------------------------------------------
# 3. FFmpeg (video / animation export)
# ---------------------------------------------------------------------------------------------
Write-Step "Checking FFmpeg (needed for video, GIF, ProRes, WebM export)"
$ff = Find-Tool "ffmpeg"
if ($ff) {
    Write-Ok "FFmpeg found: $ff"
} else {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Warn "FFmpeg not found. Installing Gyan.FFmpeg via winget..."
        try { winget install -e --id Gyan.FFmpeg --accept-package-agreements --accept-source-agreements } catch { Write-Warn "winget failed: $_" }
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
        $ff = Find-Tool "ffmpeg"
    }
    if (-not $ff) {
        Write-Warn "Falling back to a bundled static FFmpeg (pip package imageio-ffmpeg)..."
        & $VenvPython -m pip install imageio-ffmpeg
        $ff = Find-Tool "ffmpeg"
    }
    if ($ff) { Write-Ok "FFmpeg ready: $ff" } else { Write-Warn "FFmpeg is still missing: video export will be unavailable. Install it from https://www.gyan.dev/ffmpeg/builds/" }
}

# ---------------------------------------------------------------------------------------------
# 4. Shader Slang compiler (slangc)
# ---------------------------------------------------------------------------------------------
Write-Step "Checking Shader Slang compiler (slangc)"
$sl = Find-Tool "slangc"
if ($sl) {
    Write-Ok "slangc found: $sl"
} else {
    Write-Warn "slangc not found. Downloading the latest Shader Slang release from GitHub..."
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "aarch64" } else { "x86_64" }
    try {
        $Release = Invoke-RestMethod -Uri "https://api.github.com/repos/shader-slang/slang/releases/latest" -Headers @{ "User-Agent" = "JClarity-Installer" }
        # exact name: slang-<version>-windows-<arch>.zip  (NOT the *-debug-info.zip variant)
        $pattern = "^slang-[0-9.]+-windows-$arch\.zip$"
        $Asset = $Release.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
        if (-not $Asset) { throw "no asset matching $pattern in release $($Release.tag_name)" }
        $ToolsDir = Join-Path $RootDir ".tools\slang"
        New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
        $ZipPath = Join-Path $ToolsDir "slang_win.zip"
        Write-Host "    Downloading $($Asset.name) ($([math]::Round($Asset.size / 1MB)) MB)..."
        Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $ZipPath
        Expand-Archive -Path $ZipPath -DestinationPath $ToolsDir -Force
        Remove-Item $ZipPath -Force
        $sl = Find-Tool "slangc"
        if ($sl) { Write-Ok "Slang $($Release.tag_name) installed: $sl" } else { Write-Warn "Slang was unpacked, but slangc.exe was not found under $ToolsDir" }
    } catch {
        Write-Warn "Could not download Slang automatically: $_"
        Write-Warn "Download slang-*-windows-$arch.zip from https://github.com/shader-slang/slang/releases and unpack it into .tools\slang"
    }
}

# ---------------------------------------------------------------------------------------------
# 5. Self-check
# ---------------------------------------------------------------------------------------------
Write-Step "Environment check"
& $VenvPython run.py --check
Write-Step "JClarity setup complete! Start it with run_windows.bat"
