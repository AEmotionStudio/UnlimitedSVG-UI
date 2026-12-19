# Set up UnlimitedSVG-UI in this folder, on Windows. Everything it installs stays here: delete the folder to remove it.
#
#   install.bat          say what will be downloaded, ask, then install
#   install.bat -Yes     the same without asking
#   install.bat -Check   say nothing; succeed only if there is nothing to install
#
# start.bat runs this by itself when something is missing. install.sh is the same for Linux and Mac, which
# also has the list of folders this makes.
param([switch]$Yes, [switch]$Check, [switch]$Starting)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"          # Windows PowerShell downloads many times slower while drawing its bar
$Root = $PSScriptRoot
Set-Location -LiteralPath $Root

$UvDir = Join-Path $Root ".uv"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $UvDir "python"
$env:UV_CACHE_DIR = Join-Path $UvDir "cache"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:PYTHONUTF8 = "1"

$App = Join-Path $Root ".venv\Scripts\unlimitedsvg-ui.exe"
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Stamp = Join-Path $Root ".venv\.installed-lock"   # which uv.lock the app's packages came from
$Lock = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Root "uv.lock")).Hash

function Say($text) { Write-Host $text -ForegroundColor White }
function Ok($text) { Write-Host "  ok    " -ForegroundColor Green -NoNewline; Write-Host $text }
function Fail($text) { Write-Host "`n$text" -ForegroundColor Red; exit 1 }

$NeedApp = -not ((Test-Path -LiteralPath $App) -and (Test-Path -LiteralPath $Stamp) -and
                 ((Get-Content -LiteralPath $Stamp -Raw).Trim() -eq $Lock))

if ($Check) {
    if ($NeedApp) { exit 1 }
    & $Python -m unlimitedsvg_ui.runner check
    exit $LASTEXITCODE
}

if (-not [Environment]::Is64BitOperatingSystem) { Fail "UnlimitedSVG-UI needs 64-bit Windows." }

if ($NeedApp) {
    $Uv = Join-Path $UvDir "bin\uv.exe"
    if (-not (Test-Path -LiteralPath $Uv)) {
        $found = Get-Command uv -ErrorAction SilentlyContinue
        $Uv = if ($found) { $found.Source } else { $null }
    }
    Say "To install, in $Root (nothing is written outside it):"
    $size = if (Test-Path -LiteralPath $Stamp) { "an update; only what changed is downloaded" } else { "about 0.8 GB" }
    Write-Host "  UnlimitedSVG-UI's own packages, in .venv ($size)$(if (-not $Uv) { ', and uv to fetch them, in .uv\bin (20 MB)' })"
    if (-not $Yes) {
        if ([Console]::IsInputRedirected) { Fail "Run install.bat -Yes to install without being asked." }
        $answer = Read-Host "Install them? [Y/n]"
        if ($answer -and $answer -notmatch "^[Yy]") { Write-Host "Nothing installed."; exit 1 }
    }
    $free = [math]::Floor(([IO.DriveInfo]::new([IO.Path]::GetPathRoot($Root))).AvailableFreeSpace / 1GB)
    if ($free -lt 2) { Fail "This needs about 2 GB of free disk here; there is $free GB." }

    if (-not $Uv) {
        Say "Downloading uv"
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $base = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
        $work = Join-Path $UvDir "download"
        if (Test-Path -LiteralPath $work) { Remove-Item -Recurse -Force -LiteralPath $work }
        New-Item -ItemType Directory -Force -Path $work, (Join-Path $UvDir "bin") | Out-Null
        $zip = Join-Path $work "uv.zip"
        Invoke-WebRequest -UseBasicParsing -Uri $base -OutFile $zip
        Invoke-WebRequest -UseBasicParsing -Uri "$base.sha256" -OutFile "$zip.sha256"
        $expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw).Trim() -split "\s+")[0]
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash -ne $expected) { Fail "The uv download did not match its checksum. Run this again." }
        Expand-Archive -LiteralPath $zip -DestinationPath $work -Force
        Get-ChildItem -LiteralPath $work -Recurse -Filter "uv*.exe" | Move-Item -Destination (Join-Path $UvDir "bin") -Force
        Remove-Item -Recurse -Force -LiteralPath $work
        $Uv = Join-Path $UvDir "bin\uv.exe"
    }

    Say "Installing UnlimitedSVG-UI"
    & $Uv sync --locked --python 3.12
    if ($LASTEXITCODE -ne 0) { Fail "The packages could not be installed. Run this again to continue." }
    Set-Content -LiteralPath $Stamp -Value $Lock
    Ok "UnlimitedSVG-UI in .venv"
}

Say "The conversion model"
$options = @("install")
if ($Yes) { $options += "--yes" }
& $Python -m unlimitedsvg_ui.runner @options
$status = $LASTEXITCODE

if (-not $Starting) {
    Write-Host ""
    Say "UnlimitedSVG-UI is installed."
    Write-Host "Start it with start.bat."
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        Write-Host "Optional: the Assistant tab needs Ollama (https://ollama.com) and a model that can call tools."
    }
}
exit $status
