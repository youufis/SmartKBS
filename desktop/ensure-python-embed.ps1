# SmartKBS Desktop - prepare the bundled Python interpreter for Code Practice (embeddable CPython 3.11.9)
#
# Why: the desktop backend is a PyInstaller-frozen app; sys.executable is smartkb-backend.exe itself,
# so there is no standalone interpreter to run student code. This script provisions the official
# embeddable distribution into desktop\runtime\python-embed\ (gitignored), electron-builder ships it
# via extraResources to resources\python-embed\, and the backend finds it via SMARTKB_PYTHON_EXE
# (injected by desktop\main.js).
#
# Isolation: official binaries, python311._pth untouched (only the bundled python311.zip on sys.path;
# no site-packages, no pip) -> student code can only touch the standard library. Unused extensions
# (ssl / sqlite / decimal) are pruned to save ~8MB and shrink the attack surface.
#
# Idempotent: exits early when ready; use -Force to refresh. Offline build machines: drop the
# official zip at desktop\runtime\python-3.11.9-embed-amd64.zip and re-run (SHA256 is verified).

param(
    [string]$EmbedVersion = "3.11.9",
    [string]$Url = "",
    [string]$Sha256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$DESKTOP = $PSScriptRoot
$RUNTIME = Join-Path $DESKTOP "runtime"
$DEST    = Join-Path $RUNTIME "python-embed"
$ZIP     = Join-Path $RUNTIME ("python-{0}-embed-amd64.zip" -f $EmbedVersion)
if (-not $Url) { $Url = "https://www.python.org/ftp/python/{0}/python-{0}-embed-amd64.zip" -f $EmbedVersion }

$PRUNE = @("libcrypto-3.dll", "libssl-3.dll", "_ssl.pyd", "sqlite3.dll", "_sqlite3.pyd", "_decimal.pyd", "python.cat")

function Ok([string]$m)   { Write-Host ("  OK    " + $m) -ForegroundColor Green }
function Fail([string]$m) { Write-Host ("  FAILED " + $m) -ForegroundColor Red; exit 1 }

if (-not $Force -and (Test-Path (Join-Path $DEST "python.exe")) -and (Test-Path (Join-Path $DEST "python311.zip"))) {
    Ok ("python-embed already ready: " + $DEST)
    exit 0
}

New-Item -ItemType Directory -Force -Path $RUNTIME | Out-Null

if (-not (Test-Path $ZIP)) {
    Write-Host ("  downloading embeddable Python {0} ..." -f $EmbedVersion)
    $ProgressPreference = "SilentlyContinue"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $ZIP -UseBasicParsing
    } catch {
        Fail ("download failed: " + $_.Exception.Message + " ; put the official zip at " + $ZIP + " and re-run")
    }
}
if ($Sha256) {
    $hash = (Get-FileHash $ZIP -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $Sha256.ToLower()) {
        Fail ("SHA256 mismatch for " + $ZIP + ": expected " + $Sha256 + " got " + $hash)
    }
    Ok ("zip sha256 verified: " + $hash.Substring(0, 16) + "...")
}

$tmp = Join-Path $RUNTIME "_python-embed.tmp"
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Expand-Archive -Path $ZIP -DestinationPath $tmp -Force
foreach ($f in $PRUNE) {
    $p = Join-Path $tmp $f
    if (Test-Path $p) { Remove-Item $p -Force }
}
if (Test-Path $DEST) { Remove-Item $DEST -Recurse -Force }
Move-Item -LiteralPath $tmp -Destination $DEST

$embedPy = Join-Path $DEST "python.exe"
$out = & $embedPy -I -X utf8 -u -c "print(1+1)"
if ((("$out") -join "").Trim() -ne "2") { Fail ("python-embed smoke print failed: " + ($out -join " ")) }
$n = @(Get-ChildItem $DEST -Recurse -File).Count
$mb = [math]::Round(((Get-ChildItem $DEST -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Ok ("python-embed ready: {0} ({1} files, {2} MB)" -f $DEST, $n, $mb)