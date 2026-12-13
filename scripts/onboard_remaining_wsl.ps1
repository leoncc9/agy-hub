<#
.SYNOPSIS
    Interactive guided OAuth login wizard for Pro #4 (agypro4) and Pro #1 WSL backup (agypro1),
    then automatically binds both nodes into Antigravity Pro Hub (http://127.0.0.1:8787) and triggers sync.
#>
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$HubBase = "http://127.0.0.1:8787"
$Distro = "Ubuntu-24.04"
$AgyBin = "/usr/local/bin/agy"

function Bind-And-Sync {
    param(
        [string]$AccountId,
        [string]$DisplayName,
        [string]$WslUser,
        [int]$SortOrder
    )
    Write-Host "`n[Hub] 正在校验 $WslUser 的 agy usage 并自动写入桌面看板 ($AccountId)..." -ForegroundColor Cyan
    $body = @{
        id               = $AccountId
        name             = $DisplayName
        transport        = "wsl"
        transport_config = @{
            wsl_distro = $Distro
            wsl_user   = $WslUser
            agy_bin    = $AgyBin
            brain_dir  = "~/.gemini/antigravity/brain"
        }
        enabled          = $true
        checkin_enabled  = $true
        sort_order       = $SortOrder
    } | ConvertTo-Json -Depth 6

    try {
        Invoke-RestMethod -Uri "$HubBase/api/accounts/$AccountId" -Method PUT -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 10 | Out-Null
        $sync = Invoke-RestMethod -Uri "$HubBase/api/accounts/$AccountId/sync" -Method POST -TimeoutSec 90
        if ($sync.ok -and $sync.snapshot) {
            $h5 = [math]::Round($sync.snapshot.gemini_5h_rem * 100, 1)
            $wk = [math]::Round($sync.snapshot.gemini_weekly_rem * 100, 1)
            Write-Host "[OK] $DisplayName 接入并同步成功！Gemini 5h: $h5% | 周池: $wk%" -ForegroundColor Green
            return $true
        } else {
            Write-Host "[WARN] 同步返回异常: $($sync.error)" -ForegroundColor Yellow
            return $false
        }
    } catch {
        Write-Host "[ERR] 写入/同步桌面看板失败: $($_.Exception.Message)" -ForegroundColor Red
        return $false
    }
}

Clear-Host
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Antigravity Pro Hub · 剩余两号一键接入向导 (WSL 隔离)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "说明：每个号会生成官方 Google 授权链接，建议用浏览器对应账号/无痕窗口"
Write-Host "      完成授权后，把页面给出的授权码粘贴回本窗口即可。"
Write-Host ""

# ---- Step 1: Pro #4 (agypro4) ----
Write-Host ">>> [1/2] 正在接入 Pro #4 (WSL 用户: agypro4)" -ForegroundColor Yellow
wsl.exe -d $Distro -u agypro4 -- $AgyBin login --status 2>$null
if ($LASTEXITCODE -eq 0) {
    Write-Host "[INFO] agypro4 已有登录态，跳过重复登录。" -ForegroundColor Green
} else {
    Write-Host "请用你的【第 4 个 Pro 号】完成下面链接的官方授权：" -ForegroundColor White
    wsl.exe -d $Distro -u agypro4 -- $AgyBin login --no-browser
}
wsl.exe -d $Distro -u agypro4 -- $AgyBin login --status 2>$null
if ($LASTEXITCODE -eq 0) {
    Bind-And-Sync -AccountId "pro-4" -DisplayName "Pro #4 (WSL · agypro4)" -WslUser "agypro4" -SortOrder 4 | Out-Null
} else {
    Write-Host "[SKIP] agypro4 未完成登录，已跳过绑定 Pro #4。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "------------------------------------------------------------" -ForegroundColor DarkGray

# ---- Step 2: Pro #1 WSL backup (agypro1) ----
Write-Host ">>> [2/2] 接入 Pro #1 的 WSL 后台节点 (WSL 用户: agypro1)" -ForegroundColor Yellow
Write-Host "请登录与你【当前 Windows 本机 Pro #1 相同】的 Google 号（这样以后 Windows"
Write-Host "手动退登切换别的号时，Pro #1 也能继续在后台保活监控和错峰签到）。"
$ans = Read-Host "按 Enter 开始登录 agypro1（输入 s 跳过）"
if ($ans -ne "s" -and $ans -ne "S") {
    wsl.exe -d $Distro -u agypro1 -- $AgyBin login --status 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[INFO] agypro1 已有登录态，跳过重复登录。" -ForegroundColor Green
    } else {
        wsl.exe -d $Distro -u agypro1 -- $AgyBin login --no-browser
    }
    wsl.exe -d $Distro -u agypro1 -- $AgyBin login --status 2>$null
    if ($LASTEXITCODE -eq 0) {
        Bind-And-Sync -AccountId "pro-1" -DisplayName "Pro #1" -WslUser "agypro1" -SortOrder 1 | Out-Null
    } else {
        Write-Host "[SKIP] agypro1 未完成登录，Pro #1 保持当前本机模式不变。" -ForegroundColor Yellow
    }
} else {
    Write-Host "[SKIP] 已跳过 agypro1。" -ForegroundColor Yellow
}

# ---- Final Status Table ----
Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host "  当前 4 号池总览" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
try {
    $d = Invoke-RestMethod -Uri "$HubBase/api/dashboard" -TimeoutSec 10
    foreach ($a in $d.accounts) {
        $h5 = if ($a.snapshot -and $null -ne $a.snapshot.gemini_5h_rem) { "$([math]::Round($a.snapshot.gemini_5h_rem * 100, 1))%" } else { "--" }
        $wk = if ($a.snapshot -and $null -ne $a.snapshot.gemini_weekly_rem) { "$([math]::Round($a.snapshot.gemini_weekly_rem * 100, 1))%" } else { "--" }
        Write-Host ("  {0,-28} [{1,-10}] 5h: {2,-6} 周池: {3,-6} 状态: {4}" -f $a.name, $a.transport, $h5, $wk, $a.last_sync_status)
    }
    Write-Host ("`n  汇总周池: {0}% / 400%   错峰最小间距: {1}m" -f [math]::Round($d.kpis.scope_weekly_rem_sum * 100, 1), $d.stagger_status.min_gap_min) -ForegroundColor Green
} catch {
    Write-Host "无法读取桌面应用总览，请回到 Antigravity Pro Hub 窗口刷新查看。" -ForegroundColor Yellow
}

Write-Host ""
Read-Host "全部完成！按 Enter 关闭此窗口"
