<#
.SYNOPSIS
    Provision isolated Linux users inside WSL (Ubuntu-24.04) sharing ONE native Linux binary
    at /usr/local/bin/agy (~300 MB total disk instead of 1.1 GB) while keeping every user's $HOME credentials isolated.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\setup_wsl_nodes.ps1 -Users agypro1,agypro3,agypro4
#>
param(
    [string]$Distro = "Ubuntu-24.04",
    [string[]]$Users = @("agypro1", "agypro2", "agypro3", "agypro4")
)

$ErrorActionPreference = "Stop"

# Handle both PowerShell array and comma-separated string passed via -File
$UserList = @()
foreach ($item in $Users) {
    foreach ($part in ($item -split ",")) {
        $trimmed = $part.Trim()
        if ($trimmed) { $UserList += $trimmed }
    }
}

Write-Host "=== Setting up $($UserList.Count) isolated WSL users in '$Distro' (shared /usr/local/bin/agy) ===" -ForegroundColor Cyan

# Check outbound connectivity inside WSL
$netOk = (wsl.exe -d $Distro -u root -- bash -c "curl -fsSI --max-time 8 https://antigravity.google >/dev/null 2>&1 && echo OK || echo FAIL").Trim()
if ($netOk -ne "OK") {
    Write-Host "[WARN] WSL could not reach https://antigravity.google directly." -ForegroundColor Yellow
    Write-Host "       Make sure Windows TUN mode or WSL mirrored networking is active." -ForegroundColor Yellow
} else {
    Write-Host "[OK] WSL outbound connectivity to antigravity.google verified." -ForegroundColor Green
}

# Run installation cleanly via stdin (avoids Windows/PowerShell quote stripping!)
$InstallScript = @'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl ca-certificates python3 >/dev/null

if [ ! -x /usr/local/bin/agy ]; then
    echo "[WSL] Downloading official Linux agy CLI..."
    export PATH="/usr/local/bin:/usr/bin:/bin"
    curl -fsSL https://antigravity.google/cli/install.sh | bash
    FOUND=""
    for cand in /root/.local/bin/agy /root/.agy/bin/agy /usr/local/bin/agy; do
        if [ -x "$cand" ]; then
            FOUND="$(readlink -f "$cand")"
            break
        fi
    done
    if [ -z "$FOUND" ]; then
        echo "ERROR: Could not locate installed Linux agy binary" >&2
        exit 1
    fi
    if [ "$FOUND" != "/usr/local/bin/agy" ]; then
        install -m 0755 "$FOUND" /usr/local/bin/agy
        rm -f /root/.local/bin/agy /root/.agy/bin/agy
    fi
fi

echo "[WSL] Shared binary ready:"
ls -lh /usr/local/bin/agy
'@ -replace "`r`n", "`n"

Write-Host "`n--- Installing shared native Linux agy -> /usr/local/bin/agy ---" -ForegroundColor Yellow
$InstallScript | wsl.exe -d $Distro -u root -- bash -s
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install Linux agy in WSL (exit code $LASTEXITCODE)"
}

foreach ($u in $UserList) {
    Write-Host "--- Provisioning isolated user: $u ---" -ForegroundColor Green
    $uScript = "set -e; id -u $u >/dev/null 2>&1 || useradd -m -s /bin/bash $u; su - $u -c 'test -x /usr/local/bin/agy && echo OK:$u'"
    $uScript | wsl.exe -d $Distro -u root -- bash -s
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to provision WSL user $u"
    }
}

Write-Host "`n=== Next step: Sign in each Pro account once ===" -ForegroundColor Cyan
foreach ($u in $UserList) {
    Write-Host "  wsl -d $Distro -u $u -- /usr/local/bin/agy"
}
Write-Host "`nRecommended safe local settings in Antigravity Pro Hub:" -ForegroundColor Green
Write-Host "  - Poll interval: 900s (15 min) so WSL stays idle most of the time"
Write-Host "  - Quiet hours: 00:30 - 06:30 (matches human schedule)"
Write-Host "  - Staggered auto check-in: ON (60 min min gap) + random jitter 30-180s"
