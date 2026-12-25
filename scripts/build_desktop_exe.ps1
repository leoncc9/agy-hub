<#
.SYNOPSIS
    Build standalone Windows Desktop App (dist\AntigravityProHub\AntigravityProHub.exe) with PyInstaller.
#>
param(
    [switch]$CreateDesktopShortcut
)

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectDir

$VenvPy = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Host "[1/4] Creating .venv and installing desktop dependencies..." -ForegroundColor Cyan
    python -m venv .venv
    & $VenvPy -m pip install --upgrade pip -q
    & $VenvPy -m pip install pywebview pystray pillow pyinstaller -q
}

Write-Host "[2/4] Generating multi-resolution app icon..." -ForegroundColor Cyan
& $VenvPy assets\make_icon.py

Write-Host "[3/4] Packaging AntigravityProHub.exe (WebView2 + System Tray)..." -ForegroundColor Cyan
& $VenvPy -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "AntigravityProHub" `
    --icon "assets\app_icon.ico" `
    --add-data "web;web" `
    --add-data "assets;assets" `
    --hidden-import "pystray._win32" `
    --hidden-import "clr" `
    --hidden-import "webview.platforms.winforms" `
    --hidden-import "webview.platforms.edgechromium" `
    --collect-all "webview" `
    --collect-submodules "pystray" `
    --exclude-module "cffi._shimmed_dist_utils" `
    --exclude-module "cffi.recompiler" `
    --exclude-module "cffi.setuptools_ext" `
    --exclude-module "setuptools" `
    --exclude-module "pkg_resources" `
    --exclude-module "_distutils_hack" `
    --exclude-module "tkinter" `
    --exclude-module "_tkinter" `
    --exclude-module "unittest" `
    --exclude-module "pydoc" `
    --exclude-module "test" `
    desktop_app.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller exited with code $LASTEXITCODE"
}

$ExePath = Join-Path $ProjectDir "dist\AntigravityProHub\AntigravityProHub.exe"
if (-not (Test-Path $ExePath)) {
    throw "Build failed: $ExePath not found"
}

Write-Host "[4/4] Creating project root shortcut..." -ForegroundColor Cyan
$WshShell = New-Object -ComObject WScript.Shell
$OldLocalShortcut = Join-Path $ProjectDir "Antigravity Pro Hub.lnk"
if (Test-Path $OldLocalShortcut) { Remove-Item $OldLocalShortcut -Force -ErrorAction SilentlyContinue }
$LocalShortcut = Join-Path $ProjectDir "AGY Hub.lnk"
$Sc = $WshShell.CreateShortcut($LocalShortcut)
$Sc.TargetPath = $ExePath
$Sc.WorkingDirectory = Split-Path $ExePath
$Sc.IconLocation = Join-Path $ProjectDir "assets\app_icon.ico"
$Sc.Description = "AGY Hub - Quota Analytics & Smart 5h Check-in"
$Sc.Save()

if ($CreateDesktopShortcut) {
    $DesktopDir = [Environment]::GetFolderPath("Desktop")
    $OldDeskShortcut = Join-Path $DesktopDir "Antigravity Pro Hub.lnk"
    if (Test-Path $OldDeskShortcut) { Remove-Item $OldDeskShortcut -Force -ErrorAction SilentlyContinue }
    $DeskShortcut = Join-Path $DesktopDir "AGY Hub.lnk"
    $DSc = $WshShell.CreateShortcut($DeskShortcut)
    $DSc.TargetPath = $ExePath
    $DSc.WorkingDirectory = Split-Path $ExePath
    $DSc.IconLocation = Join-Path $ProjectDir "assets\app_icon.ico"
    $DSc.Description = "AGY Hub - Quota Analytics & Smart 5h Check-in"
    $DSc.Save()
    Write-Host "[OK] Desktop shortcut created: $DeskShortcut" -ForegroundColor Green
}

Write-Host "`n[DONE] Desktop App ready: $ExePath" -ForegroundColor Green
Write-Host "       Shortcut:          $LocalShortcut" -ForegroundColor Cyan
