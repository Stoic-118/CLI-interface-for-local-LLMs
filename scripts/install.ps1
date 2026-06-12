<#
.SYNOPSIS
    Install Echo on top of an existing OpenJarvis install (Windows).

.DESCRIPTION
    Adds Echo's Python dependencies to the OpenJarvis virtualenv, copies the Echo
    source into place, downloads the Kokoro voice model, generates the launcher
    commands (echo-x / echo-chat / echo-code / echo-voice) for PowerShell, cmd and
    Git Bash, and puts them on your PATH.

    Prerequisite: install OpenJarvis first (see INSTALL.md). That provides Ollama,
    the Python venv, and `rich`/`numpy`.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install.ps1
.EXAMPLE
    .\scripts\install.ps1 -VenvPython "D:\OpenJarvis\src\.venv\Scripts\python.exe" -NoModel
#>
[CmdletBinding()]
param(
    [string] $VenvPython = "C:\OpenJarvis\src\.venv\Scripts\python.exe",
    [string] $InstallDir = "C:\OpenJarvis\echo",
    [string] $BinDir     = "C:\OpenJarvis\bin",
    [switch] $NoModel
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot

function Info($m) { Write-Host "[echo] $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "[echo] $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "[echo] $m" -ForegroundColor Red; exit 1 }
function ToUnix($p) {
    $u = $p -replace '\\', '/'
    if ($u -match '^([A-Za-z]):/(.*)') { return '/' + $matches[1].ToLower() + '/' + $matches[2] }
    return $u
}

# 1. OpenJarvis venv ------------------------------------------------------
if (-not (Test-Path $VenvPython)) {
    Die @"
OpenJarvis venv Python not found at:
  $VenvPython
Install OpenJarvis first (see INSTALL.md), or pass -VenvPython <path-to-python.exe>.
"@
}
$pyver = (& $VenvPython --version) 2>&1
Info "Using $pyver at $VenvPython"

# 2. dependencies (prefer uv, which OpenJarvis installs) ------------------
$req = Join-Path $repo 'requirements.txt'
Info "Installing Echo dependencies (this can take a minute)..."
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if ($uv) { & uv pip install --python $VenvPython -r $req }
else     { & $VenvPython -m pip install -r $req }
if ($LASTEXITCODE -ne 0) { Die "dependency install failed (see output above)." }

# 3. copy source ----------------------------------------------------------
Info "Installing Echo to $InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir, (Join-Path $InstallDir 'samples') | Out-Null
Copy-Item (Join-Path $repo 'echo\*.py') $InstallDir -Force
Copy-Item (Join-Path $repo 'echo\voice_config.txt') $InstallDir -Force
Get-ChildItem (Join-Path $repo 'echo\samples') -Filter *.wav -ErrorAction SilentlyContinue |
    ForEach-Object { Copy-Item $_.FullName (Join-Path $InstallDir 'samples') -Force }

# 4. Kokoro voice model ---------------------------------------------------
if (-not $NoModel) {
    $mdir = Join-Path $InstallDir 'models'
    New-Item -ItemType Directory -Force -Path $mdir | Out-Null
    $base = 'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0'
    $ProgressPreference = 'SilentlyContinue'
    foreach ($f in 'kokoro-v1.0.onnx', 'voices-v1.0.bin') {
        $out = Join-Path $mdir $f
        if (Test-Path $out) { Info "voice model $f already present"; continue }
        Info "Downloading voice model $f (~310 MB for the .onnx)..."
        try { Invoke-WebRequest -Uri "$base/$f" -OutFile $out -UseBasicParsing }
        catch { Warn "couldn't download $f — voice mode stays off until you re-run with internet." }
    }
}

# 5. launchers ------------------------------------------------------------
Info "Creating launchers in $BinDir"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$app  = Join-Path $InstallDir 'echo_app.py'
$pyU  = ToUnix $VenvPython
$appU = ToUnix $app
$utf8 = New-Object System.Text.UTF8Encoding($false)
Get-ChildItem (Join-Path $repo 'bin') -File | ForEach-Object {
    $t = [System.IO.File]::ReadAllText($_.FullName)
    if ($_.Name -like '*.cmd') { $t = $t.Replace('__PY__', $VenvPython).Replace('__APP__', $app) }
    else                       { $t = $t.Replace('__PY__', $pyU).Replace('__APP__', $appU) }
    [System.IO.File]::WriteAllText((Join-Path $BinDir $_.Name), $t, $utf8)
}

# 6. PATH -----------------------------------------------------------------
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$onPath = $false
foreach ($e in ($userPath -split ';')) {
    if ([Environment]::ExpandEnvironmentVariables($e) -ieq $BinDir) { $onPath = $true; break }
}
if (-not $onPath) {
    [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $BinDir), 'User')
    Warn "Added $BinDir to your PATH — open a NEW terminal for it to take effect."
}

Write-Host ""
Info "Echo installed."
Info "1) Make sure a model is available:  ollama pull qwen3:8b"
Info "2) Open a NEW terminal and run:     echo-x"
Info "   (or echo-chat / echo-code <folder> / echo-voice). Type /help inside."
