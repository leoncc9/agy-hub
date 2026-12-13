<#
.SYNOPSIS
    Register or remove a Windows Scheduled Task so Antigravity Pro Hub runs silently at logon.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Uninstall
#>
param(
    [switch]$Uninstall,
    [int]$Port = 8787,
    [string]$BindHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$TaskName = "AntigravityProHub"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ServerPy = Join-Path $ProjectDir "server.py"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "[OK] Removed Scheduled Task: $TaskName" -ForegroundColor Yellow
    exit 0
}

$PythonW = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonW) {
    $PythonW = (Get-Command python.exe -ErrorAction Stop).Source
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonW `
    -Argument "`"$ServerPy`" --host $BindHost --port $Port" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 3650)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Antigravity Pro Hub — 4-account quota analytics and smart 5h check-in daemon" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Write-Host "[OK] Installed & started Scheduled Task: $TaskName" -ForegroundColor Green
Write-Host "     Dashboard: http://${BindHost}:${Port}" -ForegroundColor Cyan
