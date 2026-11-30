$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "Building flash helper (PyInstaller)..."
python -m PyInstaller `
  --noconfirm `
  --onefile `
  --console `
  --name playerok-flash `
  --distpath helper/dist `
  --workpath helper/build `
  --specpath helper/build `
  helper/flash.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Helper: helper/dist/playerok-flash.exe"
