# Start UnlimitedSVG-UI on Windows: the web page, which loads the model itself, then open the browser.
# Ctrl+C, or closing the window, stops all of it.
#
#   start.bat               start and open http://127.0.0.1:8765
#   start.bat -NoBrowser    start without opening the browser
#   start.bat -Quiet        no live panel at the bottom of the window
#   start.bat -Plain        no colour, art or live panel
#   start.bat -Port 9000    use another port for the web page
param([switch]$NoBrowser, [switch]$Quiet, [switch]$Plain, [int]$Port = 8765)

$Root = $PSScriptRoot
Set-Location -LiteralPath $Root
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$App = Join-Path $Root ".venv\Scripts\unlimitedsvg-ui.exe"
$Python = Join-Path $Root ".venv\Scripts\python.exe"

# A fresh PowerShell for each: "exit" in a script run directly would end this one too.
$Shell = (Get-Process -Id $PID).Path
$Install = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "install.ps1"))
& $Shell @Install -Check
if ($LASTEXITCODE -ne 0 -and -not [Console]::IsInputRedirected) {
    & $Shell @Install -Starting
    Write-Host ""
}
if (-not (Test-Path -LiteralPath $App)) {
    Write-Host "UnlimitedSVG-UI is not installed. Run install.bat first." -ForegroundColor Red
    exit 1
}

# A model server that is already running is used as it is. Without the model the page still opens, for editing.
$options = @("serve", "--port", "$Port")
& $Python -m unlimitedsvg_ui.runner manage
if ($LASTEXITCODE -eq 0) { $options += "--manage-engine" }
if ($Quiet) { $options += "--quiet" }
if ($Plain) { $options += "--plain" }
if (-not $NoBrowser) { $options += "--open" }
& $App @options
exit $LASTEXITCODE
