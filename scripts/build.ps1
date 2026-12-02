# Builds dist/mh-alert.exe: frontend -> Python package -> single executable.
# Usage (PowerShell, from repo root):  .\scripts\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Push-Location "$root\frontend"
npm ci
if ($LASTEXITCODE) { throw "npm ci failed" }
npm run build
if ($LASTEXITCODE) { throw "frontend build failed" }
Pop-Location

Push-Location "$root\backend"
if (-not (Test-Path .venv)) { py -3 -m venv .venv }
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -e ".[dev]"
if ($LASTEXITCODE) { throw "pip install failed" }
.\.venv\Scripts\python -m PyInstaller --noconfirm --clean mh-alert.spec
if ($LASTEXITCODE) { throw "PyInstaller failed" }
Pop-Location

New-Item -ItemType Directory -Force "$root\dist" | Out-Null
Copy-Item "$root\backend\dist\mh-alert.exe" "$root\dist\mh-alert.exe" -Force
Write-Host "`nKlart: $root\dist\mh-alert.exe" -ForegroundColor Green
