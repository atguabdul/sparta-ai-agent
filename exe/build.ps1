# Builds dist\Sparta.exe. The build tools stay in build\venv, apart from Sparta itself.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
if (-not (Test-Path build\venv)) { python -m venv build\venv }
$python = "build\venv\Scripts\python.exe"
& $python -m pip install -q --disable-pip-version-check . pyinstaller
if ($LASTEXITCODE) { throw "Installing the build tools failed." }
& $python -m PyInstaller --noconfirm --clean --log-level WARN --onefile --windowed --name Sparta `
    --icon "$PWD\exe\sparta.ico" --collect-data sparta --specpath build --workpath build\files exe\launcher.py
if ($LASTEXITCODE) { throw "The build failed." }
Get-Item dist\Sparta.exe
