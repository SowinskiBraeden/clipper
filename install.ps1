# Installs Clipper for the current user (Windows) and adds a Start Menu shortcut.
# Run:  powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$app  = Join-Path $env:LOCALAPPDATA "Clipper"

# --- dependencies -----------------------------------------------------------
$missing = @()
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { $missing += "Gyan.FFmpeg" }
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $pyArgs = @("-3") } else {
    $py = Get-Command python -ErrorAction SilentlyContinue
    $pyArgs = @()
    # the Microsoft Store stub "python.exe" has no real interpreter behind it
    if ($py -and $py.Source -like "*WindowsApps*") { $py = $null }
}
if (-not $py) { $missing += "Python.Python.3.12" }

if ($missing.Count -gt 0) {
    Write-Host "Installing: $($missing -join ', ')"
    foreach ($id in $missing) {
        winget install -e --id $id --accept-source-agreements --accept-package-agreements
    }
    Write-Host ""
    Write-Host "Dependencies installed. Close this window, open a new PowerShell and"
    Write-Host "run install.ps1 again so the new PATH is picked up."
    exit 0
}

# --- app + private venv (for drag & drop) -----------------------------------
New-Item -ItemType Directory -Force -Path $app | Out-Null
Copy-Item (Join-Path $here "clipper.py") (Join-Path $app "clipper.py") -Force

$venvPy = Join-Path $app "venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { & $py.Source @pyArgs -m venv (Join-Path $app "venv") }
& $venvPy -m pip install -q --upgrade -r (Join-Path $here "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Couldn't install tkinterdnd2 - drag & drop disabled, everything else works."
}

# --- Start Menu shortcut ----------------------------------------------------
$lnkPath = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Clipper.lnk"
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath = Join-Path $app "venv\Scripts\pythonw.exe"
$lnk.Arguments = '"' + (Join-Path $app "clipper.py") + '"'
$lnk.WorkingDirectory = $app
$lnk.Description = "Trim video/audio and export MP3 clips"
$lnk.Save()

Write-Host "Done. Launch Clipper from the Start Menu."
