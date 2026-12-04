<#
.SYNOPSIS
  One-command build: creates/uses the Python 3.12 .venv, runs pytest, runs PyInstaller (onedir, windowed, icon,
  fonts + data/ad_domains.txt bundled) and leaves dist\VidGrab\VidGrab.exe.
.EXAMPLE
  .\build.ps1            # full build
  .\build.ps1 -SkipTests # skip pytest
  .\build.ps1 -Clean     # wipe build\ and dist\ first
#>
param([switch]$SkipTests, [switch]$Clean)
# Native tools (pip, pytest, PyInstaller) write progress to stderr; PowerShell 5.1 would turn that into errors under
# ErrorActionPreference=Stop, so this script checks exit codes instead.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

function Fail($msg) { Write-Host "BUILD FAILED: $msg" -ForegroundColor Red; exit 1 }

# 0. The live install dist\VidGrab is not touched while the build runs: PyInstaller builds into dist\_stage and the
#    result is swapped in at the very end (step 5) once nothing runs from dist\VidGrab any more (VidGrab.exe, or a
#    tool it started, whose working directory alone pins the folder).
$distDir = Join-Path $PSScriptRoot "dist\VidGrab"
function Get-RunningFromDist {
    @(Get-Process -ErrorAction SilentlyContinue | Where-Object { try { $_.Path -like "$distDir\*" } catch { $false } })
}

# 1. Python 3.12 venv (the default python on this machine may be newer)
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Creating .venv with Python 3.12..."
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "could not create the 3.12 venv (is 'py -3.12' installed?)" }
}
& $py -c "import sys; assert sys.version_info[:2] == (3, 12), sys.version; print('Python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) { Fail ".venv is not Python 3.12" }

# 2. Dependencies (quiet) + the package itself
& $py -m pip install -q --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { Fail "pip install -r requirements.txt" }
& $py -m pip install -q --disable-pip-version-check -e .
if ($LASTEXITCODE -ne 0) { Fail "pip install -e ." }

# 3. Tests
if (-not $SkipTests) {
    & $py -m pytest -q
    if ($LASTEXITCODE -ne 0) { Fail "pytest" }
}

# 4. PyInstaller onedir, into dist\_stage: a running VidGrab (started at any point during the build, which takes
#    minutes) is never disturbed, and a failed build leaves the previous install whole.
if ($Clean) {
    foreach ($d in @("build", "dist")) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
}
$stage = Join-Path $PSScriptRoot "dist\_stage"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
& $py -m PyInstaller --noconfirm --clean --distpath $stage VidGrab.spec
if ($LASTEXITCODE -ne 0) { Fail "PyInstaller" }
$built = Join-Path $stage "VidGrab"
if (-not (Test-Path (Join-Path $built "VidGrab.exe"))) { Fail "$built\VidGrab.exe is missing" }

# 5. Swap the new build in. Waits (up to 30 min) for VidGrab to be closed instead of failing. The old install's bin\
#    (yt-dlp, ffmpeg, ffprobe: ~350 MB of first-run downloads) moves into the new one.
$waited = 0
while ($true) {
    $running = @(Get-RunningFromDist)
    if (-not $running.Count) { break }
    if ($waited -ge 1800) { Fail "still running from dist\VidGrab after 30 min (the new build is complete in dist\_stage); close VidGrab and run .\build.ps1 again" }
    if ($waited % 30 -eq 0) {
        $who = ($running | ForEach-Object { "$($_.ProcessName) (PID $($_.Id))" }) -join ", "
        Write-Host "the new build is ready in dist\_stage; waiting for $who to close before swapping it into dist\VidGrab..."
    }
    Start-Sleep 5
    $waited += 5
}
$old = Join-Path $PSScriptRoot "dist\_old"
if (Test-Path $old) { Remove-Item -Recurse -Force $old }
if (Test-Path $distDir) {
    Move-Item $distDir $old
    if (Test-Path $distDir) { Fail "could not move the old install aside (a shell or window open in dist\VidGrab?); the new build is complete in dist\_stage" }
}
Move-Item $built $distDir
if (-not (Test-Path (Join-Path $distDir "VidGrab.exe"))) { Fail "could not move the new build into dist\VidGrab" }
if (Test-Path (Join-Path $old "bin")) { Move-Item (Join-Path $old "bin") (Join-Path $distDir "bin") }
if (Test-Path $old) { Remove-Item -Recurse -Force $old }
Remove-Item -Recurse -Force $stage

# 6. Sanity: exe, bundled assets and the Qt multimedia (FFmpeg) backend the player needs
$exe = Join-Path $PSScriptRoot "dist\VidGrab\VidGrab.exe"
if (-not (Test-Path $exe)) { Fail "dist\VidGrab\VidGrab.exe is missing" }
$internal = Join-Path $PSScriptRoot "dist\VidGrab\_internal"
foreach ($rel in @("assets\fonts\Inter.ttf", "assets\fonts\BebasNeue-Regular.ttf", "assets\vidgrab.svg", "data\ad_domains.txt",
                   "assets\web\index.html", "assets\web\login.html", "assets\web\app.css", "assets\web\app.js",
                   "assets\web\manifest.webmanifest", "assets\web\icon-192.png",
                   "assets\yt-dlp-plugins\vidgrab\yt_dlp_plugins\postprocessor\vidgrab_heighthint.py",
                   "PySide6\plugins\multimedia\ffmpegmediaplugin.dll")) {
    if (-not (Test-Path (Join-Path $internal $rel))) { Fail "bundle is missing $rel" }
}
$av = Get-ChildItem -Recurse $internal -Filter "avcodec-*.dll" | Select-Object -First 1
if (-not $av) { Fail "bundle is missing the FFmpeg avcodec DLL (player backend)" }
$size = [math]::Round(((Get-ChildItem -Recurse "dist\VidGrab" | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host ""
Write-Host "Built $exe ($size MB onedir). bin\ (yt-dlp, ffmpeg, ffprobe) is downloaded next to the exe on first run and kept across builds." -ForegroundColor Green
