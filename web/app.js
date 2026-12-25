(() => {
  "use strict";

  function loadMaskEmailPref() {
    try {
      const saved = localStorage.getItem("agy_hub_mask_emails");
      return saved === null ? true : saved === "1";
    } catch (_) {
      return true;
    }
  }

  const state = {
    selectedAccountIds: [], // empty = all enabled
    timeRange: "7d",
    poolGroup: "gemini", // "gemini" | "3p"
    remainingBasis: "weekly", // "weekly" | "5h"
    mixBasis: "baseline", // "baseline" (14d stable avg) | "window" (selected window live)
    maskEmails: loadMaskEmailPref(),
    dashboard: null,
    editingAccountId: null,
  };

  function syncRemainingBasisUI() {
    document.querySelectorAll("#remainingBasisToggle .mini-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.basis === state.remainingBasis);
    });
  }

  function maskEmail(email) {
    const raw = String(email || "").trim();
    if (!raw || !state.maskEmails) return raw;
    const at = raw.indexOf("@");
    if (at <= 0) {
      return raw.length <= 2 ? raw[0] + "***" : raw.slice(0, 2) + "***";
    }
    const local = raw.slice(0, at);
    const domain = raw.slice(at + 1);
    let maskedLocal;
    if (local.length <= 2) {
      maskedLocal = local[0] + "***";
    } else if (local.length <= 4) {
      maskedLocal = local[0] + "***" + local.slice(-1);
    } else {
      maskedLocal = local.slice(0, 2) + "***" + local.slice(-1);
    }
    return `${maskedLocal}@${domain}`;
  }

  function maskEmailsInText(text) {
    const raw = String(text || "");
    if (!raw || !state.maskEmails) return raw;
    return raw.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, (m) => maskEmail(m));
  }

  function syncMaskEmailUI() {
    const btn = document.getElementById("maskEmailBtn");
    const label = document.getElementById("maskEmailLabel");
    const icon = document.getElementById("maskEmailIcon");
    if (!btn) return;
    const on = Boolean(state.maskEmails);
    btn.classList.toggle("is-masked", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.title = on ? "点击显示完整邮箱（当前已开启隐私打码）" : "点击开启邮箱隐私打码（方便截图分享）";
    if (label) label.textContent = on ? "邮箱已打码" : "邮箱打码";
    if (icon) {
      icon.innerHTML = on
        ? '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><line x1="1" y1="1" x2="23" y2="23"/>'
        : '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>';
    }
  }

  // ---- Formatters ----
  function fmtUsd(val, digits = 2) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    return "$" + Number(val).toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function fmtTokensCN(n) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "--";
    const num = Number(n);
    if (num >= 1e8) return (num / 1e8).toFixed(2) + " 亿";
    if (num >= 1e4) return (num / 1e4).toFixed(2) + " 万";
    return Math.round(num).toLocaleString("en-US");
  }

  function fmtPct(frac, digits = 1) {
    if (frac === null || frac === undefined) return "--";
    return (Number(frac) * 100).toFixed(digits) + "%";
  }

  function fmtCountdown(isoStr, remFrac = null) {
    if (remFrac !== null && remFrac !== undefined && Number(remFrac) >= 0.999999) {
      return { active: false, text: "未进入重置周期 · 待签到" };
    }
    if (!isoStr) return { active: false, text: "未启动倒计时" };
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime()) || dt.getUTCFullYear() <= 1971) {
      return { active: false, text: "未进入重置周期 · 待签到" };
    }
    const diffSec = Math.floor((dt.getTime() - Date.now()) / 1000);
    if (diffSec <= 0) {
      return { active: false, text: "周期已到期 · 待补签" };
    }
    const days = Math.floor(diffSec / 86400);
    const hrs = Math.floor((diffSec % 86400) / 3600);
    const mins = Math.floor((diffSec % 3600) / 60);
    const secs = diffSec % 60;
    const pad = (x) => String(x).padStart(2, "0");
    if (days > 0) {
      return { active: true, text: `${days}天${hrs}小时${pad(mins)}分后重置` };
    }
    return { active: true, text: `剩余 ${pad(hrs)}:${pad(mins)}:${pad(secs)} 重置` };
  }

  function fmtLocalTime(isoStr) {
    if (!isoStr) return "--";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime()) || dt.getUTCFullYear() <= 1971) return "--";
    return dt.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    });
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, kind = "ok") {
    const stack = document.getElementById("toastStack");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 3600);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // ---- Data Fetching ----
  async function loadDashboard() {
    const qs = new URLSearchParams();
    if (state.selectedAccountIds.length > 0) {
      qs.set("accounts", state.selectedAccountIds.join(","));
    }
    qs.set("range", state.timeRange);
    qs.set("pool", state.poolGroup);
    try {
      const data = await api(`/api/dashboard?${qs.toString()}`);
      state.dashboard = data;
      renderAll(data);
    } catch (err) {
      document.getElementById("daemonStatusText").textContent = `连接失败: ${err.message}`;
    }
  }

  // ---- Render All ----
  function renderAll(data) {
    renderHeader(data);
    renderScopeChips(data.accounts || []);
    renderHeroPanel(data);
    renderLocalHostPanel(data.local_host || {}, data.accounts || []);
    renderPoolInsights(data.recommendation || {}, data.stagger_status || {}, data.settings || {}, data.accounts || []);
    renderAccountsGrid(data.accounts || [], data.recommendation || {});
    renderCheckinLogs(data.recent_checkins || []);
    renderBillingMixAndChart(data);
  }

  function renderPoolInsights(rec, stag, settings, accounts = []) {
    const bar = document.getElementById("poolInsightBar");
    const enabledCount = accounts.filter((a) => a.enabled).length;
    const singleAccountMode = enabledCount <= 1;
    const bestOverall = rec.best_overall;
    const bestNext = rec.best_next_switch;
    let recHtml = singleAccountMode
      ? `<span class="insight-rec">✦ <strong>单号本机模式</strong>：已启用本机 5h 自动签到守护；后续有更多 Pro 号可点右上角「+ 添加池账号」</span>`
      : `<span class="insight-rec">✦ <strong>切号推荐</strong>：同步 2 个以上账号后自动计算最优消耗顺序</span>`;
    if (!singleAccountMode && bestNext) {
      recHtml = `<span class="insight-rec">✦ <strong>推荐下个切入</strong>：<strong>${escapeHtml(bestNext.account_name)}</strong>（${escapeHtml(bestNext.reason)}）</span>`;
    } else if (!singleAccountMode && bestOverall) {
      recHtml = `<span class="insight-rec">✦ <strong>当前最优</strong>：${escapeHtml(bestOverall.account_name)}（${escapeHtml(bestOverall.reason)}）</span>`;
    }

    const tags = [];
    if (!singleAccountMode) {
      if (stag.enabled) {
        if (stag.clustered) {
          tags.push(`<span class="insight-tag warn">⚠ 周期偏聚拢：${escapeHtml((stag.clustered_pair || []).join(" & "))} 仅差 ${stag.min_gap_min} 分钟</span>`);
        } else if (stag.min_gap_min != null) {
          tags.push(`<span class="insight-tag ok">错峰健康 · 最小间距 ${stag.min_gap_min}m</span>`);
        } else {
          tags.push(`<span class="insight-tag ok">自动错峰 ≥${stag.target_gap_min || 60}m 已开启</span>`);
        }
      } else {
        tags.push(`<span class="insight-tag">错峰已关闭</span>`);
      }
    }

    if (stag.quiet_hours_active) {
      tags.push(`<span class="insight-tag warn">静音时段暂停自动签到 (${escapeHtml(settings.quiet_hours_start)}–${escapeHtml(settings.quiet_hours_end)})</span>`);
    } else if (settings.quiet_hours_enabled) {
      tags.push(`<span class="insight-tag">静音 ${escapeHtml(settings.quiet_hours_start)}–${escapeHtml(settings.quiet_hours_end)}</span>`);
    }

    const minWk = Number(settings.checkin_min_weekly_pct ?? 5);
    if (minWk > 0) {
      tags.push(`<span class="insight-tag">周池 ≤${minWk}% 停签保护</span>`);
    }

    bar.innerHTML = `
      <div class="insight-left">${recHtml}</div>
      <div class="insight-right">${tags.join("")}</div>
    `;
  }

  function renderLocalHostPanel(lh, accounts) {
    const methodLabels = {
      email: "邮箱自动识别",
      fingerprint_auto: "重置指纹自动匹配",
      manual: "已确认归属",
      initial: "初始默认归属",
      suspect: "疑似已切号 · 待确认",
    };
    const pill = document.getElementById("localMatchPill");
    const suspect = Boolean(lh.switch_suspected);
    pill.textContent = suspect
      ? "⚠ 检测到疑似切号，待归属确认"
      : (methodLabels[lh.match_method] || "本机已连接");
    pill.style.borderColor = suspect ? "rgba(251, 191, 36, 0.5)" : "";
    pill.style.color = suspect ? "#fde68a" : "";

    // Populate quick slot switcher dropdown
    const sel = document.getElementById("localBindSelect");
    sel.innerHTML = accounts
      .map((a) => {
        const label = a.email ? `${a.name} (${maskEmail(a.email)})` : a.name;
        return `<option value="${escapeHtml(a.id)}" ${a.id === lh.active_account_id ? "selected" : ""}>${escapeHtml(label)}</option>`;
      })
      .join("");

    const card = document.getElementById("localHostCard");
    card.classList.toggle("is-suspect", suspect);

    const snap = lh.snapshot;
    const g5Rem = snap?.gemini_5h_rem;
    const gwRem = snap?.gemini_weekly_rem;
    const g5Pct = g5Rem != null ? Math.max(0, Math.min(100, g5Rem * 100)) : 0;
    const gwPct = gwRem != null ? Math.max(0, Math.min(100, gwRem * 100)) : 0;
    const g5Cd = snap ? fmtCountdown(snap.gemini_5h_reset, g5Rem) : { active: false, text: "未同步" };
    const gwCd = snap ? fmtCountdown(snap.gemini_weekly_reset, gwRem) : { active: false, text: "未同步" };
    const p3W = snap?.p3_weekly_rem != null ? fmtPct(snap.p3_weekly_rem, 0) : "--";
    const p35 = snap?.p3_5h_rem != null ? fmtPct(snap.p3_5h_rem, 0) : "--";
    const hasErr = lh.last_sync_status === "error" && lh.last_sync_error;

    const switchAlertHtml = suspect
      ? `
        <div class="switch-alert-box">
          <div class="switch-alert-title">检测到本机账号指纹突变，已自动暂停写入原账号防止串号</div>
          <div class="switch-alert-desc">${escapeHtml(maskEmailsInText(lh.switch_reason || "请确认当前本机登录的是账号池中的哪一个账号："))}</div>
          <div class="switch-quick-btns">
            ${accounts
              .map(
                (a) =>
                  `<button class="btn ${a.id === lh.active_account_id ? "btn-ghost" : "btn-secondary"} btn-sm local-quick-bind-btn" data-id="${escapeHtml(a.id)}">${a.id === lh.active_account_id ? "仍归属 " : "归属为 "}${escapeHtml(a.name)}</button>`
              )
              .join("")}
          </div>
        </div>
      `
      : "";

    const activeName = suspect
      ? `待确认（新登录账号）`
      : (lh.active_account_name || "未绑定");

    card.innerHTML = `
      ${switchAlertHtml}
      <div class="local-host-body">
        <div class="local-id-block">
          <div class="local-acc-row">
            <span class="status-dot ${hasErr ? "dot-err" : suspect ? "dot-warn" : g5Cd.active ? "dot-ok" : "dot-warn"}"></span>
            <span class="local-acc-name">${escapeHtml(activeName)}</span>
            <span class="local-tag">本机 Windows agy</span>
            ${snap ? `<span class="acc-state-pill ${g5Cd.active ? "state-active" : "state-needs"}">${g5Cd.active ? "5h 周期运行中" : "待 5h 签到激活"}</span>` : ""}
          </div>
          <div class="local-meta-grid">
            ${lh.active_account_email ? `<span>邮箱: ${escapeHtml(maskEmail(lh.active_account_email))}</span>` : `<span>邮箱: 未填写（可在池卡片「配置」中备注）</span>`}
            <span>上次同步: ${fmtLocalTime(lh.last_sync_at)}</span>
            <span>3P (Claude/GPT): 周 ${p3W} · 5h ${p35}</span>
          </div>
          ${hasErr ? `<div class="acc-error-banner">${escapeHtml(maskEmailsInText(lh.last_sync_error))}</div>` : ""}
        </div>

        <div class="quota-bars">
          <div class="quota-row">
            <div class="quota-row-head">
              <span class="quota-label">Gemini 5h 池 <span class="quota-pct">${fmtPct(g5Rem)}</span></span>
              <span class="quota-countdown ${!g5Cd.active && snap ? "amber" : ""}" data-countdown-iso="${g5Cd.active ? escapeHtml(snap?.gemini_5h_reset || "") : ""}">${escapeHtml(g5Cd.text)}</span>
            </div>
            <div class="bar-track">
              <div class="bar-fill ${g5Pct < 20 && snap ? "fill-low" : "fill-5h"}" style="width:${g5Pct}%"></div>
            </div>
          </div>

          <div class="quota-row">
            <div class="quota-row-head">
              <span class="quota-label">Gemini 周池 <span class="quota-pct">${fmtPct(gwRem)}</span></span>
              <span class="quota-countdown" data-countdown-iso="${gwCd.active ? escapeHtml(snap?.gemini_weekly_reset || "") : ""}">${escapeHtml(gwCd.text)}</span>
            </div>
            <div class="bar-track">
              <div class="bar-fill ${gwPct < 20 && snap ? "fill-low" : "fill-weekly"}" style="width:${gwPct}%"></div>
            </div>
          </div>
        </div>
      </div>
    `;

    card.querySelectorAll(".local-quick-bind-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.dataset.id;
        btn.disabled = true;
        try {
          await api("/api/local/bind", {
            method: "POST",
            body: JSON.stringify({ account_id: targetId, commit_pending: true }),
          });
          toast(`已将本机当前账号归属至 ${targetId}`);
          await loadDashboard();
        } catch (err) {
          toast(`归属失败: ${err.message}`, "err");
          btn.disabled = false;
        }
      });
    });
  }

  function renderHeader(data) {
    const sch = data.scheduler || {};
    const running = sch.running;
    const pollSec = sch.poll_interval_sec || 300;
    const enabledCount = (data.accounts || []).filter((a) => a.enabled).length;
    const totalCount = (data.accounts || []).length;
    const desktopHint = data.app?.desktop_mode ? " · 关闭窗口最小化到托盘" : "";
    const txt = running
      ? `后台守护运行中 · ${enabledCount}/${totalCount} 节点已启用 · 每 ${Math.round(pollSec / 60)} 分钟巡检${desktopHint}`
      : `守护进程未启动`;
    document.getElementById("daemonStatusText").textContent = txt;
    document.getElementById("globalCheckinToggle").checked = Boolean(
      data.settings?.global_checkin_enabled
    );
  }

  function renderScopeChips(accounts) {
    const container = document.getElementById("scopeChips");
    const isAll = state.selectedAccountIds.length === 0;
    const enabledCount = accounts.filter((a) => a.enabled).length;
    let html = `<button class="chip ${isAll ? "active" : ""}" data-scope="ALL">全部已启用 (${enabledCount})</button>`;
    for (const acc of accounts) {
      const active = state.selectedAccountIds.includes(acc.id);
      html += `<button class="chip ${active ? "active" : ""}" data-scope="${escapeHtml(acc.id)}">${escapeHtml(acc.name)}</button>`;
    }
    container.innerHTML = html;
    container.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.scope;
        if (val === "ALL") {
          state.selectedAccountIds = [];
        } else {
          const idx = state.selectedAccountIds.indexOf(val);
          if (idx >= 0) state.selectedAccountIds.splice(idx, 1);
          else state.selectedAccountIds = [val];
        }
        loadDashboard();
      });
    });
  }

  function renderHeroPanel(data) {
    const k = data.kpis || {};
    // KPI 1: Weekly Pool Equivalent Value
    document.getElementById("kpiWeeklyVal").textContent = fmtUsd(k.weekly_pool_value_usd);
    const conf = k.confidence || { level: "none", label: "待采集" };
    const badgeEl = document.getElementById("kpiConfidence");
    badgeEl.textContent = conf.label;
    badgeEl.className = "badge " + (
      conf.level === "high" ? "badge-high"
      : conf.level === "medium" ? "badge-medium"
      : conf.level === "low" ? "badge-low"
      : "badge-muted"
    );
    document.getElementById("kpiCalibHint").textContent =
      data.calibration_mode === "delta"
        ? "多快照扣减校准"
        : data.calibration_mode === "tier_fallback"
          ? "按池内已校准 Pro 推算"
          : (k.weekly_pool_value_usd ? "当前周期校准" : "");

    // KPI 2: 5h Pool Equivalent Value
    document.getElementById("kpiH5Val").textContent = fmtUsd(k.h5_pool_value_usd);
    document.getElementById("kpiRatioSub").textContent =
      k.ratio_5h_to_weekly != null
        ? `5h / 周扣减比: ${Number(k.ratio_5h_to_weekly).toFixed(2)}×`
        : "5h / 周扣减比: --";

    // KPI 3: Window Equivalent Spend & Deductions
    document.getElementById("kpiWindowCost").textContent = fmtUsd(k.window_cost_usd);
    const wDed = Number(k.window_weekly_deduction_pct || 0).toFixed(1).replace(/\.0$/, "");
    const h5Ded = Number(k.window_h5_deduction_pct || 0).toFixed(1).replace(/\.0$/, "");
    const turnsStr = Number(k.window_turns || 0).toLocaleString("en-US");
    const dedPrefix =
      ["bootstrap", "tier_fallback"].includes(data.calibration_mode) && !["current_cycle", "current_5h"].includes(data.time_range)
        ? "当期"
        : "";
    document.getElementById("kpiWindowSub").textContent = `${dedPrefix}周 -${wDed}% · 5h -${h5Ded}% · ${turnsStr} 轮`;

    // KPI 4: Cache Hit Rate & Structure
    document.getElementById("kpiCacheHit").textContent =
      k.cache_hit_rate_pct != null ? `${Number(k.cache_hit_rate_pct).toFixed(1)}%` : "--";
    const srcLabels = {
      self_recent: `参考本号近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      local_recent: `参考本机号近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      pool_recent: `参考全池近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      pool_measured: `参考全池实测结构 (${fmtTokensCN(k.structure_tokens)})`,
      preset: "基准预设 (尚无对话日志)",
    };
    document.getElementById("kpiStructureSub").textContent = k.structure_measured
      ? `实测结构 (${fmtTokensCN(k.total_tokens)})`
      : (srcLabels[k.structure_source] || "基准预设 (尚无对话日志)");

    // Table Header & Rows
    const isWeeklyRem = state.remainingBasis === "weekly";
    const useBaselineMix = state.mixBasis === "baseline" && (data.capacity_table_baseline || []).length > 0;
    const remSum = isWeeklyRem ? Number(k.scope_weekly_rem_sum ?? 0) : Number(k.scope_h5_rem_sum ?? 0);
    const remPctStr = Number(k.active_snap_accounts || 0) > 0
      ? `${(remSum * 100).toFixed(Number(k.scope_account_count || 1) > 1 ? 0 : 1)}%`
      : "--";
    document.getElementById("remainingColHeader").textContent = isWeeklyRem
      ? `周池预计剩余 (${remPctStr})`
      : `5h 池预计剩余 (${remPctStr})`;

    const scopeAccs = (data.accounts || []).filter((a) => (data.scope_account_ids || []).includes(a.id));
    const scopeLabel = state.selectedAccountIds.length === 1 && scopeAccs[0]
      ? scopeAccs[0].name
      : `全池 ${k.scope_account_count || scopeAccs.length} 号(含全部额度)`;
    const mixPct = useBaselineMix
      ? Number(k.baseline_mix?.cache_hit_rate_pct ?? k.cache_hit_rate_pct ?? 0).toFixed(1)
      : Number(k.cache_hit_rate_pct ?? 0).toFixed(1);
    const mixNoteEl = document.getElementById("capacityMixNote");
    if (mixNoteEl) {
      if (useBaselineMix) {
        const bSrc = k.baseline_mix?.source || "local_3d";
        const bLabelMap = {
          local_3d: `折算按本机3天均线 ${mixPct}%`,
          local_14d: `折算按本机14天均线 ${mixPct}%`,
          self_3d: `折算按本号3天均线 ${mixPct}%`,
          self_14d: `折算按本号14天均线 ${mixPct}%`,
          pool_14d: `折算按全池14天均线 ${mixPct}%`,
          pool_all: `折算按全池历史均线 ${mixPct}%`,
          preset: `折算按预设均线 ${mixPct}%`,
        };
        mixNoteEl.textContent = `额度: ${scopeLabel} · ${bLabelMap[bSrc] || `折算按本机均线 ${mixPct}%`}`;
      } else {
        mixNoteEl.textContent = `额度: ${scopeLabel} · 折算按当前窗口缓存 ${mixPct}%`;
      }
    }

    const tbody = document.getElementById("capacityTableBody");
    const rows = useBaselineMix ? (data.capacity_table_baseline || []) : (data.capacity_table || []);
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">暂无模型配置</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((r) => {
        const remVal = isWeeklyRem ? r.scope_remaining_tokens : r.scope_remaining_h5_tokens;
        return `
          <tr>
            <td class="col-left model-name-cell">${escapeHtml(r.display_name)}</td>
            <td class="col-right num-muted">$${Number(r.weighted_price_per_1m).toFixed(4)}</td>
            <td class="col-right num-muted">${fmtTokensCN(r.weekly_capacity_tokens)}</td>
            <td class="col-right num-muted">${fmtTokensCN(r.h5_capacity_tokens)}</td>
            <td class="col-right num-bright">${fmtTokensCN(remVal)}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderAccountsGrid(accounts, rec = {}) {
    const bestNextId = rec?.best_next_switch?.account_id || "";
    // Summary pills across the entire Pro Account Pool
    const enabled = accounts.filter((a) => a.enabled);
    const withSnap = enabled.filter((a) => a.snapshot);
    const totalWRem = withSnap.reduce(
      (s, a) => s + Number(a.snapshot.gemini_weekly_rem_effective ?? a.snapshot.gemini_weekly_rem ?? 0),
      0
    );
    const totalH5Rem = withSnap.reduce(
      (s, a) => s + Number(a.snapshot.gemini_5h_rem_effective ?? a.snapshot.gemini_5h_rem ?? 0),
      0
    );
    const active5hCount = withSnap.filter((a) => a.gemini_5h_active).length;
    const remoteCount = enabled.filter((a) => a.has_remote_node).length;

    const remotePill =
      remoteCount > 0 || enabled.length > 1
        ? `<span class="summary-pill">后台独立节点 <strong>${remoteCount}/${enabled.length}</strong></span>`
        : "";
    document.getElementById("fleetSummaryPills").innerHTML = `
      <span class="summary-pill">池内已录快照 <strong>${withSnap.length}/${enabled.length}</strong></span>
      <span class="summary-pill">汇总周池 <strong>${(totalWRem * 100).toFixed(0)}%</strong> / ${enabled.length * 100}%</span>
      <span class="summary-pill">汇总 5h 池 <strong>${(totalH5Rem * 100).toFixed(0)}%</strong> / ${enabled.length * 100}%</span>
      <span class="summary-pill">5h 周期运行 <strong>${active5hCount}/${enabled.length}</strong></span>
      ${remotePill}
    `;

    const transportNames = {
      local_only: "纯本机切换",
      instabox: "InstaBox",
      wsl: "WSL 后台",
      ssh: "SSH VPS",
      docker: "Docker",
      http_pull: "HTTP Agent",
      http_push: "HTTP Push",
    };

    const grid = document.getElementById("accountsGrid");
    grid.innerHTML = accounts
      .map((acc) => {
        const snap = acc.snapshot;
        const g5Rem = snap?.gemini_5h_rem_effective ?? snap?.gemini_5h_rem;
        const gwRem = snap?.gemini_weekly_rem_effective ?? snap?.gemini_weekly_rem;
        const g5Cd = snap ? fmtCountdown(snap.gemini_5h_reset, g5Rem) : { active: false, text: "暂无快照" };
        const gwCd = snap ? fmtCountdown(snap.gemini_weekly_reset, gwRem) : { active: false, text: "暂无快照" };

        const isLocal = Boolean(acc.is_local_active);
        const canOp = Boolean(acc.can_operate_now);
        const needsCheckin = acc.enabled && snap && !g5Cd.active;
        const hasErr = acc.last_sync_status === "error" && acc.last_sync_error;
        const isTransientErr = hasErr && acc.sync_error_severity === "transient";

        let dotClass = "dot-off";
        let statePill = `<span class="acc-state-pill state-off">已停用</span>`;
        if (acc.enabled) {
          if (isTransientErr) {
            dotClass = "dot-warn";
            statePill = `<span class="acc-state-pill state-warn">网络波动 · 重连中</span>`;
          } else if (hasErr) {
            dotClass = "dot-err";
            statePill = `<span class="acc-state-pill state-err">同步异常</span>`;
          } else if (isLocal) {
            dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
            statePill = `<span class="acc-state-pill pill-local-active">● 本机使用中</span>`;
          } else if (acc.has_remote_node && snap) {
            dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
            statePill = g5Cd.active
              ? `<span class="acc-state-pill pill-remote-online">后台在线 · 5h运行中</span>`
              : `<span class="acc-state-pill state-needs">后台在线 · 待补签</span>`;
          } else if (snap) {
            dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
            statePill = g5Cd.active
              ? `<span class="acc-state-pill pill-cached">缓存推算 · 5h运行中</span>`
              : `<span class="acc-state-pill state-needs">5h周期已到期</span>`;
          } else {
            dotClass = "dot-off";
            statePill = `<span class="acc-state-pill state-off">待同步 / 待接入</span>`;
          }
        }

        const g5Pct = g5Rem != null ? Math.max(0, Math.min(100, g5Rem * 100)) : 0;
        const gwPct = gwRem != null ? Math.max(0, Math.min(100, gwRem * 100)) : 0;
        const p3W = snap?.p3_weekly_rem != null ? fmtPct(snap.p3_weekly_rem, 0) : "--";
        const p35 = snap?.p3_5h_rem != null ? fmtPct(snap.p3_5h_rem, 0) : "--";
        const rangeCost = fmtUsd(acc.range_stats?.cost_usd || 0);
        const rangeTurns = Number(acc.range_stats?.turns || 0).toLocaleString("en-US");
        const tLabel = transportNames[acc.transport] || acc.transport;

        return `
          <article class="account-card ${isLocal ? "local-active-card" : ""} ${needsCheckin && !isLocal ? "needs-checkin" : ""} ${!acc.enabled ? "disabled-card" : ""}" data-account-id="${escapeHtml(acc.id)}">
            <div class="acc-top">
              <div>
                <div class="acc-title-wrap">
                  <span class="status-dot ${dotClass}"></span>
                  <span class="acc-name">${escapeHtml(acc.name)}</span>
                  <span class="transport-tag">${escapeHtml(tLabel)}</span>
                  ${acc.id === bestNextId ? `<span class="pill-recommend">✦ 推荐切入</span>` : ""}
                  ${Number(acc.consecutive_failures || 0) >= 2 ? `<span class="pill-fail-badge">连续失败 ${acc.consecutive_failures} 次</span>` : ""}
                </div>
                <div class="acc-meta">
                  ${acc.email ? escapeHtml(maskEmail(acc.email)) + " · " : ""}上次同步: ${fmtLocalTime(acc.last_sync_at)}
                </div>
              </div>
              ${statePill}
            </div>

            <div class="quota-bars">
              <div class="quota-row">
                <div class="quota-row-head">
                  <span class="quota-label">Gemini 5h 池 <span class="quota-pct">${fmtPct(g5Rem)}</span></span>
                  <span class="quota-countdown ${needsCheckin ? "amber" : ""}" data-countdown-iso="${g5Cd.active ? escapeHtml(snap?.gemini_5h_reset || "") : ""}">${escapeHtml(g5Cd.text)}</span>
                </div>
                <div class="bar-track">
                  <div class="bar-fill ${g5Pct < 20 && snap ? "fill-low" : "fill-5h"}" style="width:${g5Pct}%"></div>
                </div>
              </div>

              <div class="quota-row">
                <div class="quota-row-head">
                  <span class="quota-label">Gemini 周池 <span class="quota-pct">${fmtPct(gwRem)}</span></span>
                  <span class="quota-countdown" data-countdown-iso="${gwCd.active ? escapeHtml(snap?.gemini_weekly_reset || "") : ""}">${escapeHtml(gwCd.text)}</span>
                </div>
                <div class="bar-track">
                  <div class="bar-fill ${gwPct < 20 && snap ? "fill-low" : "fill-weekly"}" style="width:${gwPct}%"></div>
                </div>
              </div>
            </div>

            <div class="acc-secondary-strip">
              <span>3P (Claude/GPT): 周 ${p3W} · 5h ${p35}</span>
              <span>窗口消耗: ${rangeCost} (${rangeTurns} 轮)</span>
            </div>

            ${hasErr ? `<div class="acc-error-banner ${isTransientErr ? "is-warn" : ""}">${isTransientErr ? "单次网络抖动（下轮将自动重连）：" : ""}${escapeHtml(maskEmailsInText(acc.last_sync_error))}</div>` : ""}

            <div class="acc-actions">
              <label class="mini-switch ${!acc.enabled ? "is-disabled" : ""}">
                <input type="checkbox" class="acc-auto-toggle" data-id="${escapeHtml(acc.id)}" ${acc.checkin_enabled ? "checked" : ""} ${!acc.enabled ? "disabled" : ""} />
                <span class="switch-track"></span>
                <span>5h 自动签到</span>
              </label>
              <div class="acc-btn-group">
                ${!isLocal ? `<button class="btn btn-ghost btn-sm acc-set-local-btn" data-id="${escapeHtml(acc.id)}" title="纯本地记账标记（不修改任何登录凭据）：当你在官方 Antigravity 手动退出旧号并登录此号后，点此标记归属">标记本机在用</button>` : ""}
                <button class="btn btn-secondary btn-sm acc-sync-btn" data-id="${escapeHtml(acc.id)}" ${!canOp ? "disabled" : ""} title="${canOp ? "立即同步此账号" : "未配置后台节点且非本机当前账号"}">同步</button>
                <button class="btn btn-primary btn-sm acc-checkin-btn" data-id="${escapeHtml(acc.id)}" ${!canOp ? "disabled" : ""} title="${canOp ? "立即用 gemini-4-hydrogen-low 触发 5h 重置周期" : "需切到本机或绑定 WSL/SSH 后台节点"}">立即签到</button>
                <button class="btn btn-ghost btn-sm acc-edit-btn" data-id="${escapeHtml(acc.id)}">配置</button>
              </div>
            </div>
          </article>
        `;
      })
      .join("");

    // Bind card actions
    grid.querySelectorAll(".acc-set-local-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        btn.disabled = true;
        btn.textContent = "绑定中...";
        try {
          await api("/api/local/bind", {
            method: "POST",
            body: JSON.stringify({ account_id: id, commit_pending: true, sync_now: true }),
          });
          toast(`已将本机当前使用切换为 ${id} 并完成同步`);
          await loadDashboard();
        } catch (err) {
          toast(`切换归属失败: ${err.message}`, "err");
          await loadDashboard();
        }
      });
    });
    grid.querySelectorAll(".acc-auto-toggle").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const id = chk.dataset.id;
        try {
          await api(`/api/accounts/${encodeURIComponent(id)}`, {
            method: "PUT",
            body: JSON.stringify({ checkin_enabled: chk.checked }),
          });
          toast(`${id} 自动签到已${chk.checked ? "开启" : "关闭"}`);
          loadDashboard();
        } catch (err) {
          toast(err.message, "err");
          chk.checked = !chk.checked;
        }
      });
    });

    grid.querySelectorAll(".acc-sync-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        btn.disabled = true;
        btn.textContent = "同步中...";
        try {
          const res = await api(`/api/accounts/${encodeURIComponent(id)}/sync`, { method: "POST" });
          toast(`${id} 同步完成（新增 ${res.new_events || 0} 条日志）`);
          await loadDashboard();
        } catch (err) {
          toast(`${id} 同步失败: ${err.message}`, "err");
          await loadDashboard();
        }
      });
    });

    grid.querySelectorAll(".acc-checkin-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        btn.disabled = true;
        btn.textContent = "签到中...";
        try {
          const res = await api(`/api/accounts/${encodeURIComponent(id)}/checkin`, {
            method: "POST",
            body: JSON.stringify({ pool_group: "gemini", force: true }),
          });
          toast(`${id} 签到成功 · 耗时 ${res.duration_sec}s · 新重置 ${fmtLocalTime(res.after_5h_reset)}`);
          await loadDashboard();
        } catch (err) {
          toast(`${id} 签到失败: ${err.message}`, "err");
          await loadDashboard();
        }
      });
    });

    grid.querySelectorAll(".acc-edit-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const acc = (state.dashboard?.accounts || []).find((a) => a.id === btn.dataset.id);
        if (acc) openAccountModal(acc);
      });
    });
  }

  function renderCheckinLogs(logs) {
    const tbody = document.getElementById("checkinLogsBody");
    if (!logs.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">暂无签到记录 — 5h 周期到期后将自动补签，或点击账号卡片“立即签到”</td></tr>`;
      return;
    }
    tbody.innerHTML = logs
      .map((l) => {
        const trig = l.trigger_type === "auto_smart" ? "智能到期" : l.trigger_type === "manual" ? "手动" : l.trigger_type;
        const stCls = l.status === "success" ? "log-status-ok" : l.status === "error" ? "log-status-err" : "log-status-skip";
        const stLabel = l.status === "success" ? "成功" : l.status === "error" ? "失败" : "跳过";
        const extra = l.status === "success"
          ? `新周期至 ${fmtLocalTime(l.after_5h_reset)}`
          : maskEmailsInText(l.message || "");
        const isLong = extra.length > 90;
        return `
          <tr>
            <td>${fmtLocalTime(l.started_at)}</td>
            <td>${escapeHtml(l.account_name || l.account_id)}</td>
            <td>${escapeHtml(trig)}</td>
            <td>
              <div>${escapeHtml(l.model)}</div>
              <div class="muted-note">${Number(l.tokens_used || 0).toLocaleString("en-US")} tok · ${Number(l.duration_sec || 0).toFixed(1)}s</div>
            </td>
            <td>
              <span class="${stCls}">${stLabel}</span>
              <div class="muted-note log-detail ${isLong ? "is-clamped" : ""}" ${isLong ? `title="点击展开/收起完整详情：${escapeHtml(extra)}"` : ""}>${escapeHtml(extra)}</div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".log-detail.is-clamped").forEach((el) => {
      el.addEventListener("click", () => {
        el.classList.toggle("is-expanded");
      });
    });
  }

  function renderBillingMixAndChart(data) {
    const k = data.kpis || {};
    const mix = k.billing_mix || {};
    const sCache = (mix.share_cache || 0) * 100;
    const sInput = (mix.share_input || 0) * 100;
    const sOutput = (mix.share_output || 0) * 100;
    const mixSubEl = document.getElementById("mixDetailSub");
    if (mixSubEl) {
      mixSubEl.textContent = k.structure_measured
        ? "当前窗口实测缓存读取 / 新鲜输入 / 输出思考占比"
        : "当前窗口样本不足，下方结构参考近 14 天实测占比";
    }

    document.getElementById("billingMixBar").innerHTML = `
      <div class="mix-seg-cache" style="width:${sCache.toFixed(2)}%" title="缓存读取 ${sCache.toFixed(1)}%"></div>
      <div class="mix-seg-input" style="width:${sInput.toFixed(2)}%" title="新鲜输入 ${sInput.toFixed(1)}%"></div>
      <div class="mix-seg-output" style="width:${sOutput.toFixed(2)}%" title="输出+思考 ${sOutput.toFixed(1)}%"></div>
    `;

    document.getElementById("billingMixLegend").innerHTML = `
      <span class="legend-item"><i class="legend-dot mix-seg-cache"></i>缓存读取 ${sCache.toFixed(1)}% (${fmtTokensCN(mix.cache_read_tokens || 0)})</span>
      <span class="legend-item"><i class="legend-dot mix-seg-input"></i>新鲜输入 ${sInput.toFixed(1)}% (${fmtTokensCN(mix.input_tokens || 0)})</span>
      <span class="legend-item"><i class="legend-dot mix-seg-output"></i>输出/思考 ${sOutput.toFixed(1)}% (${fmtTokensCN(mix.output_tokens || 0)})</span>
    `;

    // Daily SVG Bar Chart
    const series = data.daily_series || [];
    const chartEl = document.getElementById("dailySpendChart");
    if (!series.length) {
      chartEl.innerHTML = `<div class="empty-cell">当前时间窗口暂无消耗日志</div>`;
    } else {
      const sliced = series.slice(-14);
      const maxCost = Math.max(...sliced.map((d) => Number(d.cost_usd || 0)), 0.01);
      const w = 480;
      const h = 138;
      const padL = 8;
      const padR = 8;
      const padT = 22;
      const padB = 22;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const step = plotW / sliced.length;
      const barW = Math.max(10, Math.min(28, step * 0.58));

      const bars = sliced
        .map((d, i) => {
          const val = Number(d.cost_usd || 0);
          const bh = Math.max(3, (val / maxCost) * plotH);
          const x = padL + i * step + (step - barW) / 2;
          const y = padT + (plotH - bh);
          const dayShort = String(d.day || "").slice(5);
          return `
            <g>
              <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="url(#barGrad)">
                <title>${d.day}: $${val.toFixed(2)} (${d.turns} 轮, ${fmtTokensCN(d.total_tokens)} tok)</title>
              </rect>
              <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 5).toFixed(1)}" text-anchor="middle" fill="#94a3b8" font-size="9.5" font-family="monospace">$${val >= 10 ? val.toFixed(0) : val.toFixed(1)}</text>
              <text x="${(x + barW / 2).toFixed(1)}" y="${(h - 6).toFixed(1)}" text-anchor="middle" fill="#64748b" font-size="9.5">${dayShort}</text>
            </g>
          `;
        })
        .join("");

      chartEl.innerHTML = `
        <svg viewBox="0 0 ${w} ${h}" width="100%" height="145" role="img" aria-label="每日等效消耗柱状图">
          <defs>
            <linearGradient id="barGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#38bdf8"/>
              <stop offset="100%" stop-color="#10b981"/>
            </linearGradient>
          </defs>
          <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="rgba(148,163,184,0.16)" stroke-width="1"/>
          ${bars}
        </svg>
      `;
    }

    // Model Breakdown
    const mb = data.model_breakdown || [];
    const mbEl = document.getElementById("modelBreakdown");
    if (!mb.length) {
      mbEl.innerHTML = "";
    } else {
      mbEl.innerHTML = mb
        .map((m) => {
          const tot = Number(m.input_tokens || 0) + Number(m.cache_read_tokens || 0) + Number(m.output_tokens || 0);
          return `
            <div class="mb-row">
              <span class="mb-name">${escapeHtml(m.model_family)}</span>
              <span class="mb-meta">${fmtUsd(m.cost_usd)} · ${fmtTokensCN(tot)} · ${m.turns} 轮</span>
            </div>
          `;
        })
        .join("");
    }
  }

  // ---- Live 1s Countdown Ticker ----
  setInterval(() => {
    document.querySelectorAll("[data-countdown-iso]").forEach((el) => {
      const iso = el.dataset.countdownIso;
      if (!iso) return;
      const cd = fmtCountdown(iso);
      el.textContent = cd.text;
    });
  }, 1000);

  // ---- Account Modal ----
  function renderTransportFields(transport, cfg = {}) {
    const box = document.getElementById("transportFieldsBox");
    if (transport === "local_only" || transport === "local") {
      box.innerHTML = `
        <div class="transport-tip">
          <strong>纯本机切换模式</strong>：不绑定独立后台节点。当你在本机 Antigravity 切换到此账号时，上方「本机当前使用」栏会自动识别并更新它的额度与对话日志，同时为它执行 5h 自动签到。<br/>
          如果想在<strong>切走本机后依然 24/7 自动 5h 签到</strong>，请改选 <code>WSL</code> / <code>SSH</code> / <code>Docker</code> 绑定后台隔离节点。
        </div>
      `;
    } else if (transport === "instabox") {
      box.innerHTML = `
        <div class="form-row three-col">
          <label class="field"><span>工作机名 (box)</span><input id="cfgIbBox" value="${escapeHtml(cfg.box_name || "")}" placeholder="mybox" /></label>
          <label class="field"><span>WSL 发行版</span><input id="cfgWslDistro" value="${escapeHtml(cfg.wsl_distro || "Ubuntu-24.04")}" /></label>
          <label class="field"><span>WSL 用户</span><input id="cfgWslUser" value="${escapeHtml(cfg.wsl_user || "")}" placeholder="ubuntu" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>WSL 内 ib 路径</span><input id="cfgIbBin" value="${escapeHtml(cfg.ib_bin || "")}" placeholder="/home/ubuntu/.local/bin/ib" /></label>
          <label class="field"><span>远端 HOME</span><input id="cfgRemoteHome" value="${escapeHtml(cfg.remote_home || "/data/home")}" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>远端 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "/data/home/.local/bin/agy")}" /></label>
          <label class="field"><span>远端 brain 目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "/data/home/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">
          通过 <code>wsl ... ib exec &lt;box&gt;</code> 纯只读采集官方 <code>agy usage --json</code> 与对话日志，绝不触碰或重启工作机上的其他服务。
        </div>
      `;
    } else if (transport === "wsl") {
      box.innerHTML = `
        <div class="form-row two-col">
          <label class="field"><span>WSL 发行版名称</span><input id="cfgWslDistro" value="${escapeHtml(cfg.wsl_distro || "Ubuntu-24.04")}" /></label>
          <label class="field"><span>隔离 Linux 用户名</span><input id="cfgWslUser" value="${escapeHtml(cfg.wsl_user || "agypro2")}" placeholder="agypro2 / agypro3 / agypro4" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>容器内 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "agy")}" /></label>
          <label class="field"><span>brain 日志目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "~/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">
          单机 4 开推荐：运行 <code>scripts/setup_wsl_nodes.ps1</code> 即可在 Ubuntu-24.04 内创建独立用户，再执行 <code>wsl -d Ubuntu-24.04 -u agypro2 -- agy</code> 完成官方 OAuth 登录。
        </div>
      `;
    } else if (transport === "ssh") {
      box.innerHTML = `
        <div class="form-row three-col">
          <label class="field"><span>SSH 主机 / IP</span><input id="cfgSshHost" value="${escapeHtml(cfg.ssh_host || "")}" placeholder="1.2.3.4" /></label>
          <label class="field"><span>端口</span><input id="cfgSshPort" type="number" value="${escapeHtml(cfg.ssh_port || 22)}" /></label>
          <label class="field"><span>SSH 登录用户</span><input id="cfgSshUser" value="${escapeHtml(cfg.ssh_user || "root")}" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>私钥路径 (可选)</span><input id="cfgSshKey" value="${escapeHtml(cfg.ssh_key || "")}" placeholder="~/.ssh/id_ed25519" /></label>
          <label class="field"><span>known_hosts 路径 (可选，填写则严格校验)</span><input id="cfgSshKnownHosts" value="${escapeHtml(cfg.ssh_known_hosts || "")}" placeholder="~/.ssh/known_hosts" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>远端降权执行用户 (可选)</span><input id="cfgSshRunAs" value="${escapeHtml(cfg.ssh_run_as || "")}" placeholder="例如 botuser（留空则同登录用户）" /></label>
          <label class="field"><span>远端 HOME (可选)</span><input id="cfgRemoteHome" value="${escapeHtml(cfg.remote_home || "")}" placeholder="例如 /data/home" /></label>
        </div>
        <div class="form-row two-col">
          <label class="field"><span>远端 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "agy")}" /></label>
          <label class="field"><span>远端 brain 日志目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "~/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">通过免密 SSH 远端只读采集官方 <code>agy usage --json</code> 与日志；填写「降权用户」后以 <code>runuser</code>/<code>sudo -n</code> 隔离权限执行，不污染目标用户目录属主。</div>
      `;
    } else if (transport === "docker") {
      box.innerHTML = `
        <div class="form-row two-col">
          <label class="field"><span>Docker 容器名</span><input id="cfgDockerContainer" value="${escapeHtml(cfg.docker_container || "agy-pro-2")}" /></label>
          <label class="field"><span>容器用户 (可选)</span><input id="cfgDockerUser" value="${escapeHtml(cfg.docker_user || "")}" /></label>
        </div>
        <div class="transport-tip">配套 <code>docker/docker-compose.yml</code> 一键拉起独立容器，每容器内 <code>docker exec -it agy-pro-2 agy</code> 登录 1 个 Pro 号。</div>
      `;
    } else if (transport === "http_pull") {
      box.innerHTML = `
        <div class="form-row two-col">
          <label class="field"><span>Agent URL</span><input id="cfgAgentUrl" value="${escapeHtml(cfg.agent_url || "http://127.0.0.1:8791")}" /></label>
          <label class="field"><span>Bearer Token</span><input id="cfgAgentToken" value="${escapeHtml(cfg.agent_token || "")}" /></label>
        </div>
        <div class="transport-tip">在远端节点运行：<code>python3 node_agent.py --serve --host 0.0.0.0 --port 8791 --token YOUR_TOKEN</code></div>
      `;
    } else {
      const hubTok = state.dashboard?.settings?.hub_api_token || "<HUB_TOKEN>";
      const accId = document.getElementById("accId").value || "pro-4";
      box.innerHTML = `
        <div class="transport-tip">
          适合 NAT/内网机器主动上报。在远端执行：<br/>
          <code>python3 node_agent.py --push --hub http://&lt;本机IP&gt;:8787 --account ${escapeHtml(accId)} --token ${escapeHtml(hubTok)} --auto-checkin</code>
        </div>
      `;
    }
  }

  function collectTransportConfig(transport) {
    const val = (id, fb = "") => (document.getElementById(id)?.value ?? fb).trim();
    const excludeBaseline = Boolean(document.getElementById("accExcludeBaseline")?.checked);
    const withBaselineFlag = (obj) => {
      if (excludeBaseline || transport === "instabox") {
        obj.exclude_from_local_baseline = excludeBaseline;
      }
      return obj;
    };
    if (transport === "local_only" || transport === "local") {
      return withBaselineFlag({});
    }
    if (transport === "instabox") {
      return withBaselineFlag({
        box_name: val("cfgIbBox", ""),
        wsl_distro: val("cfgWslDistro", "Ubuntu-24.04"),
        wsl_user: val("cfgWslUser", ""),
        ib_bin: val("cfgIbBin", "ib"),
        remote_home: val("cfgRemoteHome", "/data/home"),
        agy_bin: val("cfgAgyBin", "/data/home/.local/bin/agy"),
        brain_dir: val("cfgBrainDir", "/data/home/.gemini/antigravity/brain"),
      });
    }
    if (transport === "wsl") {
      return withBaselineFlag({
        wsl_distro: val("cfgWslDistro", "Ubuntu-24.04"),
        wsl_user: val("cfgWslUser"),
        agy_bin: val("cfgAgyBin", "agy"),
        brain_dir: val("cfgBrainDir", "~/.gemini/antigravity/brain"),
      });
    }
    if (transport === "ssh") {
      const cfg = {
        ssh_host: val("cfgSshHost"),
        ssh_port: Number(val("cfgSshPort", "22")) || 22,
        ssh_user: val("cfgSshUser", "root"),
        ssh_key: val("cfgSshKey"),
        agy_bin: val("cfgAgyBin", "agy"),
        brain_dir: val("cfgBrainDir", "~/.gemini/antigravity/brain"),
      };
      const kh = val("cfgSshKnownHosts");
      const runAs = val("cfgSshRunAs");
      const rHome = val("cfgRemoteHome");
      if (kh) cfg.ssh_known_hosts = kh;
      if (runAs) cfg.ssh_run_as = runAs;
      if (rHome) cfg.remote_home = rHome;
      return withBaselineFlag(cfg);
    }
    if (transport === "docker") {
      return withBaselineFlag({
        docker_container: val("cfgDockerContainer"),
        docker_user: val("cfgDockerUser"),
        agy_bin: "agy",
        brain_dir: "~/.gemini/antigravity/brain",
      });
    }
    if (transport === "http_pull") {
      return withBaselineFlag({
        agent_url: val("cfgAgentUrl"),
        agent_token: val("cfgAgentToken"),
      });
    }
    return withBaselineFlag({});
  }

  function openAccountModal(acc = null) {
    state.editingAccountId = acc ? acc.id : null;
    document.getElementById("accountModalTitle").textContent = acc ? `编辑节点 · ${acc.name}` : "添加 Pro 账号节点";
    document.getElementById("accId").value = acc ? acc.id : "";
    document.getElementById("accName").value = acc ? acc.name : "";
    document.getElementById("accEmail").value = acc ? (acc.email || "") : "";
    document.getElementById("accTransport").value = acc ? (acc.transport === "local" ? "local_only" : acc.transport) : "local_only";
    document.getElementById("accCheckinModel").value = acc ? (acc.checkin_model || "gemini-4-hydrogen-low") : "gemini-4-hydrogen-low";
    document.getElementById("accEnabled").checked = acc ? Boolean(acc.enabled) : true;
    document.getElementById("accCheckinEnabled").checked = acc ? Boolean(acc.checkin_enabled) : true;
    document.getElementById("accCheckin3pEnabled").checked = acc ? Boolean(acc.checkin_3p_enabled) : false;
    const accCfg = acc?.transport_config || {};
    const excludeBaseline = accCfg.exclude_from_local_baseline !== undefined
      ? Boolean(accCfg.exclude_from_local_baseline)
      : (acc?.transport === "instabox");
    document.getElementById("accExcludeBaseline").checked = excludeBaseline;

    const delBtn = document.getElementById("deleteAccountBtn");
    delBtn.classList.toggle("hidden", !acc);

    const resBox = document.getElementById("testConnResult");
    resBox.classList.add("hidden");
    resBox.textContent = "";

    renderTransportFields(document.getElementById("accTransport").value, acc?.transport_config || {});
    document.getElementById("accountModalBackdrop").classList.remove("hidden");
  }

  function closeAccountModal() {
    document.getElementById("accountModalBackdrop").classList.add("hidden");
  }

  // ---- Settings Modal ----
  async function openSettingsModal() {
    try {
      const [{ settings }, autoRes] = await Promise.all([
        api("/api/settings"),
        api("/api/app/autostart").catch(() => ({ enabled: false })),
      ]);
      document.getElementById("setPollInterval").value = settings.poll_interval_sec ?? 300;
      document.getElementById("setJitterMin").value = settings.checkin_jitter_min_sec ?? 30;
      document.getElementById("setJitterMax").value = settings.checkin_jitter_max_sec ?? 180;
      document.getElementById("setMinWeeklyPct").value = settings.checkin_min_weekly_pct ?? 5;
      document.getElementById("setStaggerGap").value = settings.stagger_min_gap_min ?? 60;
      document.getElementById("setCooldown").value = settings.checkin_cooldown_sec ?? 1800;
      document.getElementById("setStaggerEnabled").checked = Boolean(settings.stagger_enabled ?? true);
      const pool = Array.isArray(settings.checkin_prompt_pool) && settings.checkin_prompt_pool.length
        ? settings.checkin_prompt_pool
        : [settings.checkin_prompt || "Reply with OK only."];
      document.getElementById("setPromptPool").value = pool.join("\n");

      document.getElementById("setQuietEnabled").checked = Boolean(settings.quiet_hours_enabled);
      document.getElementById("setQuietStart").value = settings.quiet_hours_start || "01:00";
      document.getElementById("setQuietEnd").value = settings.quiet_hours_end || "06:00";

      document.getElementById("setAlertThreshold").value = settings.alert_failure_threshold ?? 3;
      document.getElementById("setWebhookType").value = settings.alert_webhook_type || "auto";
      document.getElementById("setWebhookUrl").value = settings.alert_webhook_url || "";
      document.getElementById("setTgChatId").value = settings.alert_telegram_chat_id || "";

      document.getElementById("setHubToken").value = settings.hub_api_token ?? "";
      document.getElementById("setAutostart").checked = Boolean(autoRes.enabled);
      document.getElementById("setPricingJson").value = JSON.stringify(settings.pricing_rules || {}, null, 2);

      const slBtn = document.getElementById("installStatuslineBtn");
      slBtn.textContent = state.dashboard?.local_host?.statusline_installed
        ? "✓ 已启用 agy 邮箱自动上报"
        : "启用 agy 邮箱自动上报";

      document.getElementById("settingsModalBackdrop").classList.remove("hidden");
    } catch (err) {
      toast(`加载设置失败: ${err.message}`, "err");
    }
  }

  function closeSettingsModal() {
    document.getElementById("settingsModalBackdrop").classList.add("hidden");
  }

  // ---- Wire Global Events ----
  document.getElementById("poolChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".chip");
    if (!btn) return;
    state.poolGroup = btn.dataset.pool;
    document.querySelectorAll("#poolChips .chip").forEach((c) => c.classList.toggle("active", c === btn));
    loadDashboard();
  });

  document.getElementById("rangeChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".chip");
    if (!btn) return;
    state.timeRange = btn.dataset.range;
    document.querySelectorAll("#rangeChips .chip").forEach((c) => c.classList.toggle("active", c === btn));
    // Auto-sync remaining column basis with selected window (user can still override manually)
    state.remainingBasis = state.timeRange === "current_5h" ? "5h" : "weekly";
    syncRemainingBasisUI();
    loadDashboard();
  });

  document.getElementById("mixBasisToggle")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".mini-tab");
    if (!btn) return;
    state.mixBasis = btn.dataset.mix;
    document.querySelectorAll("#mixBasisToggle .mini-tab").forEach((b) => b.classList.toggle("active", b === btn));
    if (state.dashboard) renderHeroPanel(state.dashboard);
  });

  document.getElementById("remainingBasisToggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".mini-tab");
    if (!btn) return;
    state.remainingBasis = btn.dataset.basis;
    syncRemainingBasisUI();
    if (state.dashboard) renderHeroPanel(state.dashboard);
  });

  document.getElementById("globalCheckinToggle").addEventListener("change", async (e) => {
    const checked = e.target.checked;
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ global_checkin_enabled: checked }),
      });
      toast(`全局 5h 自动签到已${checked ? "开启" : "暂停"}`);
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
      e.target.checked = !checked;
    }
  });

  document.getElementById("syncAllBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/sync-all", { method: "POST" });
      const okCount = (res.results || []).filter((r) => r.ok).length;
      toast(`全部同步完成：${okCount}/${(res.results || []).length} 个节点成功`);
      await loadDashboard();
    } catch (err) {
      toast(`同步失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("checkinDormantBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/checkin-all", {
        method: "POST",
        body: JSON.stringify({ pool_group: "gemini", force: false }),
      });
      const results = res.results || [];
      const done = results.filter((r) => r.ok && !r.skipped).length;
      const skip = results.filter((r) => r.skipped).length;
      toast(`一键补签完成：触发 ${done} 个，跳过已激活 ${skip} 个`);
      await loadDashboard();
    } catch (err) {
      toast(`补签失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("localBindSelect").addEventListener("change", async (e) => {
    const targetId = e.target.value;
    if (!targetId) return;
    try {
      await api("/api/local/bind", {
        method: "POST",
        body: JSON.stringify({ account_id: targetId, commit_pending: true }),
      });
      toast(`已将本机当前账号归属至 ${targetId}`);
      await loadDashboard();
    } catch (err) {
      toast(`切换归属失败: ${err.message}`, "err");
      await loadDashboard();
    }
  });

  document.getElementById("localSyncBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "同步中...";
    try {
      const res = await api("/api/local/sync", { method: "POST" });
      if (res.switch_suspected) {
        toast("检测到本机疑似切号，请在本机栏确认归属槽位", "err");
      } else if (res.auto_switched) {
        toast(`自动识别切号：${res.reason}`);
      } else {
        toast(`本机同步完成（归属 ${res.account_id}，新增 ${res.new_events || 0} 条日志）`);
      }
      await loadDashboard();
    } catch (err) {
      toast(`本机同步失败: ${err.message}`, "err");
      await loadDashboard();
    } finally {
      btn.disabled = false;
      btn.textContent = "同步本机";
    }
  });

  document.getElementById("localCheckinBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "签到中...";
    try {
      const res = await api("/api/local/checkin", {
        method: "POST",
        body: JSON.stringify({ pool_group: "gemini", force: true }),
      });
      toast(`本机账号签到成功 · 耗时 ${res.duration_sec}s · 新重置 ${fmtLocalTime(res.after_5h_reset)}`);
      await loadDashboard();
    } catch (err) {
      toast(`本机签到失败: ${err.message}`, "err");
      await loadDashboard();
    } finally {
      btn.disabled = false;
      btn.textContent = "本机立即签到";
    }
  });

  document.getElementById("refreshLogsBtn").addEventListener("click", loadDashboard);
  document.getElementById("addAccountBtn").addEventListener("click", () => openAccountModal(null));
  document.getElementById("closeAccountModal").addEventListener("click", closeAccountModal);
  document.getElementById("openSettingsBtn").addEventListener("click", openSettingsModal);
  document.getElementById("closeSettingsModal").addEventListener("click", closeSettingsModal);
  document.getElementById("cancelSettingsBtn").addEventListener("click", closeSettingsModal);

  document.getElementById("accTransport").addEventListener("change", (e) => {
    renderTransportFields(e.target.value, {});
    if (!state.editingAccountId && e.target.value === "instabox") {
      document.getElementById("accExcludeBaseline").checked = true;
    }
  });

  document.getElementById("testConnBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const resBox = document.getElementById("testConnResult");
    const transport = document.getElementById("accTransport").value;
    const draft = {
      transport,
      transport_config: collectTransportConfig(transport),
    };
    btn.disabled = true;
    btn.textContent = "测试中...";
    resBox.classList.add("hidden");
    try {
      const res = await api("/api/accounts/test-draft", {
        method: "POST",
        body: JSON.stringify(draft),
      });
      const s = res.snapshot || {};
      resBox.className = "test-result ok";
      resBox.textContent = `连接成功 · Gemini 周池 ${fmtPct(s.gemini_weekly_rem)} · 5h 池 ${fmtPct(s.gemini_5h_rem)} (重置: ${s.gemini_5h_reset || "未启动"})`;
    } catch (err) {
      resBox.className = "test-result err";
      resBox.textContent = `测试失败: ${err.message}`;
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连接";
    }
  });

  document.getElementById("accountForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const transport = document.getElementById("accTransport").value;
    const payload = {
      id: document.getElementById("accId").value.trim() || undefined,
      name: document.getElementById("accName").value.trim(),
      email: document.getElementById("accEmail").value.trim(),
      transport,
      transport_config: collectTransportConfig(transport),
      checkin_model: document.getElementById("accCheckinModel").value,
      enabled: document.getElementById("accEnabled").checked,
      checkin_enabled: document.getElementById("accCheckinEnabled").checked,
      checkin_3p_enabled: document.getElementById("accCheckin3pEnabled").checked,
    };
    try {
      if (state.editingAccountId) {
        await api(`/api/accounts/${encodeURIComponent(state.editingAccountId)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
      } else {
        await api("/api/accounts", {
          method: "POST",
          body: JSON.stringify(payload),
        });
      }
      closeAccountModal();
      toast("节点配置已保存");
      await loadDashboard();
    } catch (err) {
      toast(`保存失败: ${err.message}`, "err");
    }
  });

  document.getElementById("deleteAccountBtn").addEventListener("click", async () => {
    if (!state.editingAccountId) return;
    if (!confirm(`确定删除节点 ${state.editingAccountId} 及其历史快照吗？`)) return;
    try {
      await api(`/api/accounts/${encodeURIComponent(state.editingAccountId)}`, { method: "DELETE" });
      closeAccountModal();
      toast("节点已删除");
      await loadDashboard();
    } catch (err) {
      toast(`删除失败: ${err.message}`, "err");
    }
  });

  document.getElementById("copyHubTokenBtn").addEventListener("click", async () => {
    const val = document.getElementById("setHubToken").value;
    try {
      await navigator.clipboard.writeText(val);
      toast("Token 已复制到剪贴板");
    } catch {
      toast("请手动全选复制", "err");
    }
  });

  document.getElementById("testWebhookBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "推送中...";
    try {
      const res = await api("/api/alerts/test", {
        method: "POST",
        body: JSON.stringify({
          alert_webhook_url: document.getElementById("setWebhookUrl").value.trim(),
          alert_webhook_type: document.getElementById("setWebhookType").value,
          alert_telegram_chat_id: document.getElementById("setTgChatId").value.trim(),
        }),
      });
      toast(res.skipped ? "已触发桌面托盘通知（未填 Webhook URL）" : "Webhook 与桌面测试告警发送成功！");
    } catch (err) {
      toast(`告警推送失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试告警";
    }
  });

  document.getElementById("installStatuslineBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await api("/api/local/install-statusline", { method: "POST" });
      btn.textContent = "✓ 已启用 agy 邮箱自动上报";
      toast("已写入官方 ~/.gemini/antigravity-cli/settings.json，下次打开 agy 即自动同步邮箱");
      await loadDashboard();
    } catch (err) {
      toast(`配置失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("exportBackupBtn").addEventListener("click", () => {
    window.location.href = "/api/export/backup";
    toast("开始下载 JSON 备份文件");
  });

  document.getElementById("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    let pricingRules;
    try {
      pricingRules = JSON.parse(document.getElementById("setPricingJson").value);
    } catch (err) {
      toast(`定价表 JSON 语法错误: ${err.message}`, "err");
      return;
    }
    const promptLines = document
      .getElementById("setPromptPool")
      .value.split(/\r?\n/)
      .map((x) => x.trim())
      .filter(Boolean);

    try {
      const jMin = Number(document.getElementById("setJitterMin").value) || 0;
      const jMax = Math.max(jMin, Number(document.getElementById("setJitterMax").value) || jMin);
      const res = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          poll_interval_sec: Number(document.getElementById("setPollInterval").value) || 300,
          checkin_after_reset_delay_sec: Math.max(10, jMin),
          checkin_jitter_min_sec: jMin,
          checkin_jitter_max_sec: jMax,
          checkin_min_weekly_pct: Number(document.getElementById("setMinWeeklyPct").value) || 0,
          stagger_enabled: document.getElementById("setStaggerEnabled").checked,
          stagger_min_gap_min: Number(document.getElementById("setStaggerGap").value) || 60,
          checkin_cooldown_sec: Number(document.getElementById("setCooldown").value) || 1800,
          checkin_prompt: promptLines[0] || "Reply with OK only.",
          checkin_prompt_pool: promptLines.length ? promptLines : ["Reply with OK only."],
          quiet_hours_enabled: document.getElementById("setQuietEnabled").checked,
          quiet_hours_start: document.getElementById("setQuietStart").value || "01:00",
          quiet_hours_end: document.getElementById("setQuietEnd").value || "06:00",
          alert_failure_threshold: Number(document.getElementById("setAlertThreshold").value) || 3,
          alert_webhook_type: document.getElementById("setWebhookType").value,
          alert_webhook_url: document.getElementById("setWebhookUrl").value.trim(),
          alert_telegram_chat_id: document.getElementById("setTgChatId").value.trim(),
          pricing_rules: pricingRules,
        }),
      });
      await api("/api/app/autostart", {
        method: "POST",
        body: JSON.stringify({ enabled: document.getElementById("setAutostart").checked }),
      }).catch(() => {});
      closeSettingsModal();
      toast(`设置已保存（重算 ${res.recomputed_events || 0} 条日志费用）`);
      await loadDashboard();
    } catch (err) {
      toast(`保存设置失败: ${err.message}`, "err");
    }
  });

  // Boot & Auto-refresh every 30s
  syncMaskEmailUI();
  document.getElementById("maskEmailBtn")?.addEventListener("click", () => {
    state.maskEmails = !state.maskEmails;
    try {
      localStorage.setItem("agy_hub_mask_emails", state.maskEmails ? "1" : "0");
    } catch (_) {}
    syncMaskEmailUI();
    if (state.dashboard) {
      renderAll(state.dashboard);
    }
  });

  let _firstPaintNotified = false;
  function notifyDesktopWindowReady() {
    if (_firstPaintNotified) return;
    _firstPaintNotified = true;
    const sendReady = () => {
      fetch("/api/window/ready", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      }).catch(() => {});
    };
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => requestAnimationFrame(sendReady));
    } else {
      sendReady();
    }
  }
  Promise.resolve(loadDashboard()).finally(notifyDesktopWindowReady);
  setInterval(loadDashboard, 30000);
})();
