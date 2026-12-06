$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Write-Host "Setting up Roshi's Tyler Tech MCP..." -ForegroundColor Cyan
if (-not (Test-Path (Join-Path $Root ".venv"))) {
    python -m venv (Join-Path $Root ".venv")
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -e $Root
Write-Host "Registering & self-healing https://roshi.tyler.local/ with Roshi Server Manager..." -ForegroundColor Cyan
& $Py -m tyler_tech_mcp.cli heal-host --elevate
Write-Host "Roshi's Tyler Tech MCP installed! Checking Tyler Tech account setup..." -ForegroundColor Green
& $Py -m tyler_tech_mcp.cli ensure-setup
Write-Host "Ready! Run: .\tylertech-tool.ps1 doctor" -ForegroundColor Green
