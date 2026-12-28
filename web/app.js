(() => {
  "use strict";

  const THEME_KEY = "agy_hub_theme";
  const MASK_KEY = "agy_hub_mask_emails";
  const MIX_BASIS_KEY = "agy_hub_mix_basis";
  const VALID_MIX_BASES = new Set(["today", "3d", "7d", "30d", "window"]);
  const $ = (id) => document.getElementById(id);

  const loadPref = (key, fb) => {
    try {
      const v = localStorage.getItem(key);
      return v === null ? fb : v;
    } catch {
      return fb;
    }
  };

  const state = {
    theme: loadPref(THEME_KEY, "dark") === "light" ? "light" : "dark",
    maskEmails: loadPref(MASK_KEY, "1") === "1",
    selectedAccountIds: [],
    timeRange: "7d",
    poolGroup: "gemini",
    remainingBasis: "weekly",
    mixBasis: (() => {
      const saved = loadPref(MIX_BASIS_KEY, "30d");
      return VALID_MIX_BASES.has(saved) ? saved : "30d";
    })(),
    selectedDay: "",
    calOpen: false,
    calYear: new Date().getFullYear(),
    calMonth: new Date().getMonth(),
    activeMenuSelectId: "",
    settingsTab: "schedule",
    expandedLogs: new Set(),
    dashboard: null,
    editingAccountId: null,
    kpiTexts: {},
    chartSig: "",
    localCardMode: "",
  };

  // ---- Motion Primitives SlidingNumber (Odometer Slot Digits) ----
  const _DIGITS_HTML = "0123456789".split("").map((d) => `<span class="sn-digit">${d}</span>`).join("");

  function renderSlidingText(elId, formattedStr) {
    const el = $(elId);
    if (!el) return;
    const text = String(formattedStr ?? "--");
    const prev = state.kpiTexts[elId];
    if (prev === text && el.querySelector(".sn-wrap")) return;
    state.kpiTexts[elId] = text;

    if (!/\d/.test(text)) {
      el.textContent = text;
      return;
    }

    const pattern = text.replace(/\d/g, "#");
    const existingWrap = el.querySelector(":scope > .sn-wrap");
    const existingPattern = existingWrap?.dataset.pattern || "";
    const chars = Array.from(text);

    if (existingWrap && existingPattern === pattern) {
      const tracks = existingWrap.querySelectorAll(".sn-track");
      let di = 0;
      chars.forEach((ch) => {
        if (ch >= "0" && ch <= "9") {
          const tr = tracks[di++];
          if (tr) {
            tr.classList.remove("no-anim");
            tr.style.transform = `translate3d(0, -${Number(ch) * 1.12}em, 0)`;
          }
        }
      });
      return;
    }

    const animateFromZero = prev !== undefined;
    const wrap = document.createElement("span");
    wrap.className = "sn-wrap";
    wrap.dataset.pattern = pattern;
    wrap.setAttribute("aria-label", text);

    const tracksToRoll = [];
    chars.forEach((ch) => {
      if (ch >= "0" && ch <= "9") {
        const col = document.createElement("span");
        col.className = "sn-col";
        col.setAttribute("aria-hidden", "true");
        const track = document.createElement("span");
        track.className = "sn-track no-anim";
        track.innerHTML = _DIGITS_HTML;
        const target = Number(ch);
        const startDigit = animateFromZero ? ((target + 7) % 10) : target;
        track.style.transform = `translate3d(0, -${startDigit * 1.12}em, 0)`;
        col.appendChild(track);
        wrap.appendChild(col);
        if (animateFromZero) tracksToRoll.push({ track, target });
      } else {
        const sp = document.createElement("span");
        sp.className = "sn-static";
        sp.setAttribute("aria-hidden", "true");
        sp.textContent = ch;
        wrap.appendChild(sp);
      }
    });

    el.innerHTML = "";
    el.appendChild(wrap);
    if (tracksToRoll.length) {
      void wrap.offsetWidth;
      requestAnimationFrame(() => {
        tracksToRoll.forEach(({ track, target }) => {
          track.classList.remove("no-anim");
          track.style.transform = `translate3d(0, -${target * 1.12}em, 0)`;
        });
      });
    }
  }

  function animateKpi(elId, targetVal, fmtFn) {
    if (targetVal === null || targetVal === undefined || Number.isNaN(Number(targetVal))) {
      renderSlidingText(elId, "--");
      return;
    }
    renderSlidingText(elId, fmtFn(Number(targetVal)));
  }

  // ---- Aceternity UI Pointer-Tracking Spotlight Aura (Single rAF-Throttled Listener) ----
  let _spotCard = null;
  let _spotX = 0;
  let _spotY = 0;
  let _spotRaf = 0;
  document.addEventListener("pointermove", (e) => {
    const card = e.target.closest?.(".card, .account-card");
    if (!card) return;
    _spotCard = card;
    _spotX = e.clientX;
    _spotY = e.clientY;
    if (!_spotRaf) {
      _spotRaf = requestAnimationFrame(() => {
        _spotRaf = 0;
        if (!_spotCard) return;
        const r = _spotCard.getBoundingClientRect();
        _spotCard.style.setProperty("--mx", `${(_spotX - r.left).toFixed(1)}px`);
        _spotCard.style.setProperty("--my", `${(_spotY - r.top).toFixed(1)}px`);
      });
    }
  }, { passive: true });

  function triggerIconMorph(svgEl) {
    if (!svgEl) return;
    svgEl.classList.remove("icon-morph");
    void svgEl.getBoundingClientRect();
    svgEl.classList.add("icon-morph");
  }

  function syncSegThumb(ctrlOrId, animate = true) {
    const ctrl = typeof ctrlOrId === "string" ? $(ctrlOrId) : ctrlOrId;
    if (!ctrl) return;
    let thumb = ctrl.querySelector(":scope > .seg-thumb");
    if (!thumb) {
      thumb = document.createElement("span");
      thumb.className = "seg-thumb no-anim";
      thumb.setAttribute("aria-hidden", "true");
      ctrl.prepend(thumb);
    }
    const active = ctrl.querySelector(":scope > .seg-btn.active");
    if (!active || active.offsetWidth === 0) return;
    const firstReady = !thumb.classList.contains("is-ready");
    if (!animate || firstReady) thumb.classList.add("no-anim");
    else thumb.classList.remove("no-anim");
    thumb.style.width = `${active.offsetWidth}px`;
    thumb.style.transform = `translate3d(${active.offsetLeft}px, 0, 0)`;
    ctrl.classList.add("has-thumb");
    if (firstReady) {
      void thumb.offsetWidth;
      thumb.classList.add("is-ready");
      thumb.classList.remove("no-anim");
    } else if (!animate) {
      void thumb.offsetWidth;
      thumb.classList.remove("no-anim");
    }
  }

  function syncAllSegThumbs(animate = false) {
    document.querySelectorAll(".seg-control").forEach((c) => syncSegThumb(c, animate));
  }

  let _themeSwitchTimer = 0;

  // ---- Theme Engine (iOS True Dark / Light + Windows DWM Sync) ----
  function applyTheme(theme, persist = true, animate = false) {
    const next = theme === "light" ? "light" : "dark";
    if (animate) {
      document.documentElement.classList.add("is-theme-switching");
      clearTimeout(_themeSwitchTimer);
      _themeSwitchTimer = setTimeout(() => document.documentElement.classList.remove("is-theme-switching"), 320);
    }
    state.theme = next;
    document.documentElement.dataset.theme = next;
    if (persist) {
      try { localStorage.setItem(THEME_KEY, next); } catch {}
    }
    const btn = $("themeToggleBtn");
    if (btn) {
      btn.title = next === "dark" ? "切换到浅色外观" : "切换到深色外观";
      btn.setAttribute("aria-pressed", next === "light" ? "true" : "false");
    }
    const icon = $("themeToggleIcon");
    if (icon) {
      icon.innerHTML = next === "dark"
        ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
        : '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>';
      if (animate) triggerIconMorph(icon);
    }
    try { window.pywebview?.api?.on_theme?.(next); } catch {}
    fetch("/api/window/theme", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme: next }),
    }).catch(() => {});
  }

  // ---- Privacy Masking ----
  function maskEmail(email) {
    const raw = String(email || "").trim();
    if (!raw || !state.maskEmails) return raw;
    const at = raw.indexOf("@");
    if (at <= 0) return raw.length <= 2 ? raw[0] + "***" : raw.slice(0, 2) + "***";
    const local = raw.slice(0, at);
    const domain = raw.slice(at + 1);
    const maskedLocal = local.length <= 2
      ? local[0] + "***"
      : local.length <= 4
        ? local[0] + "***" + local.slice(-1)
        : local.slice(0, 2) + "***" + local.slice(-1);
    return `${maskedLocal}@${domain}`;
  }

  function maskEmailsInText(text) {
    const raw = String(text || "");
    if (!raw || !state.maskEmails) return raw;
    return raw.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, (m) => maskEmail(m));
  }

  function syncMaskEmailUI(animate = false) {
    const btn = $("maskEmailBtn");
    if (!btn) return;
    const on = Boolean(state.maskEmails);
    btn.classList.toggle("is-masked", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.title = on ? "隐私打码已开启，点击显示完整邮箱 (快捷键 M)" : "点击开启邮箱隐私打码 (快捷键 M)";
    const icon = $("maskEmailIcon");
    if (icon) {
      icon.innerHTML = on
        ? '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><line x1="1" y1="1" x2="23" y2="23"/>'
        : '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>';
      if (animate) triggerIconMorph(icon);
    }
  }

  // ---- Formatters & Shared UI Builders ----
  const escapeHtml = (s) => String(s ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  const fmtUsd = (val, digits = 2) => (val === null || val === undefined || Number.isNaN(Number(val)))
    ? "--"
    : "$" + Number(val).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });

  const fmtTokensCN = (n) => {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "--";
    const num = Number(n);
    if (num >= 1e8) return (num / 1e8).toFixed(2) + " 亿";
    if (num >= 1e4) return (num / 1e4).toFixed(2) + " 万";
    return Math.round(num).toLocaleString("en-US");
  };

  const fmtPct = (frac, digits = 1) => (frac === null || frac === undefined)
    ? "--" : (Number(frac) * 100).toFixed(digits) + "%";

  function fmtCountdown(isoStr, remFrac = null) {
    if (remFrac !== null && remFrac !== undefined && Number(remFrac) >= 0.999999) {
      return { active: false, text: "未激活 · 待签到" };
    }
    if (!isoStr) return { active: false, text: "未启动倒计时" };
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime()) || dt.getUTCFullYear() <= 1971) {
      return { active: false, text: "未激活 · 待签到" };
    }
    const diffSec = Math.floor((dt.getTime() - Date.now()) / 1000);
    if (diffSec <= 0) return { active: false, text: "周期已到期 · 待补签" };
    const days = Math.floor(diffSec / 86400);
    const hrs = Math.floor((diffSec % 86400) / 3600);
    const mins = Math.floor((diffSec % 3600) / 60);
    const secs = diffSec % 60;
    const pad = (x) => String(x).padStart(2, "0");
    if (days > 0) return { active: true, text: `${days}天 ${hrs}h${pad(mins)}m 后重置` };
    return { active: true, text: `${pad(hrs)}:${pad(mins)}:${pad(secs)} 后重置` };
  }

  function fmtLocalTime(isoStr) {
    if (!isoStr) return "--";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime()) || dt.getUTCFullYear() <= 1971) return "--";
    return dt.toLocaleString("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
  }

  function fmtLocalHM(isoStr) {
    if (!isoStr) return "";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime()) || dt.getUTCFullYear() <= 1971) return "";
    return dt.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function fmtRemMinutesShort(mins) {
    const total = Math.max(0, Math.round(Number(mins || 0)));
    const h = Math.floor(total / 60);
    const m = total % 60;
    return h > 0 ? `${h}h${String(m).padStart(2, "0")}m` : `${m}m`;
  }

  function todayLocalIso() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }

  function shiftDayIso(dayStr, deltaDays) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dayStr || ""));
    if (!m) return todayLocalIso();
    const dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + Number(deltaDays || 0));
    const p = (n) => String(n).padStart(2, "0");
    return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())}`;
  }

  function setSelectedDay(dayStr) {
    const next = String(dayStr || "").trim();
    closeCalendarPopover();
    if (next === state.selectedDay) return;
    state.selectedDay = next;
    loadDashboard();
  }

  function renderCalendarPopover(slideDir = "") {
    const grid = $("calDaysGrid");
    const titleEl = $("calMonthTitle");
    if (!grid || !titleEl) return;
    if (slideDir) {
      grid.classList.remove("slide-next", "slide-prev");
      void grid.offsetWidth;
      grid.classList.add(slideDir === "next" ? "slide-next" : "slide-prev");
    }
    const year = state.calYear;
    const month = state.calMonth;
    titleEl.textContent = `${year}年 ${month + 1}月`;

    const today = todayLocalIso();
    const todayDate = new Date();
    const nextBtn = $("calNextMonth");
    if (nextBtn) {
      nextBtn.disabled = year > todayDate.getFullYear() || (year === todayDate.getFullYear() && month >= todayDate.getMonth());
    }
    const clrBtn = $("calClearBtn");
    if (clrBtn) clrBtn.disabled = !state.selectedDay;

    const availSet = new Set(state.dashboard?.available_days || []);
    const firstDow = (new Date(year, month, 1).getDay() + 6) % 7; // Monday = 0
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const daysInPrev = new Date(year, month, 0).getDate();
    const totalCells = Math.ceil((firstDow + daysInMonth) / 7) * 7;
    const p = (n) => String(n).padStart(2, "0");

    const cells = [];
    for (let i = 0; i < totalCells; i++) {
      let y = year, m = month, d = 1, outside = false;
      if (i < firstDow) {
        outside = true;
        d = daysInPrev - firstDow + i + 1;
        m = month - 1;
        if (m < 0) { m = 11; y -= 1; }
      } else if (i >= firstDow + daysInMonth) {
        outside = true;
        d = i - (firstDow + daysInMonth) + 1;
        m = month + 1;
        if (m > 11) { m = 0; y += 1; }
      } else {
        d = i - firstDow + 1;
      }
      const iso = `${y}-${p(m + 1)}-${p(d)}`;
      const isFuture = iso > today;
      const isToday = iso === today;
      const isSel = iso === state.selectedDay;
      const hasData = availSet.has(iso);
      const cls = [
        "cal-day",
        outside ? "is-outside" : "",
        isFuture ? "is-future" : (!hasData && !outside ? "is-empty-past" : ""),
        isToday ? "is-today" : "",
        isSel ? "is-selected" : "",
        hasData ? "has-data" : "",
      ].filter(Boolean).join(" ");
      cells.push(`<button type="button" class="${cls}" data-day="${iso}" ${isFuture ? "disabled" : ""}>${d}</button>`);
    }
    grid.innerHTML = cells.join("");
  }

  // ---- Unified Apple HIG Frosted-Glass Dropdown Menu Portal ----
  const IOS_SELECT_MAP = {
    scopeSelect: { btnId: "scopeSelectBtn", valId: "scopeSelectVal", align: "left" },
    mixBasisSelect: { btnId: "mixBasisSelectBtn", valId: "mixBasisSelectVal", align: "right" },
    localBindSelect: { btnId: "localBindSelectBtn", valId: "localBindSelectVal", align: "right" },
    accTransport: { btnId: "accTransportBtn", valId: "accTransportVal", align: "left", matchWidth: true },
    accCheckinModel: { btnId: "accCheckinModelBtn", valId: "accCheckinModelVal", align: "left", matchWidth: true },
    setWebhookType: { btnId: "setWebhookTypeBtn", valId: "setWebhookTypeVal", align: "left", matchWidth: true },
  };

  function syncIosSelect(selectId) {
    const cfg = IOS_SELECT_MAP[selectId];
    const sel = $(selectId);
    if (!cfg || !sel) return;
    const opt = sel.options[sel.selectedIndex] || sel.options[0];
    const valEl = $(cfg.valId);
    if (valEl) valEl.textContent = opt ? (opt.dataset.display || opt.textContent) : "--";
    if (selectId === "scopeSelect") {
      $(cfg.btnId)?.classList.toggle("is-filtered", Boolean(sel.value && sel.value !== "ALL"));
    }
  }

  function closeIosMenu() {
    const portal = $("iosMenuPortal");
    if (portal) {
      portal.classList.remove("is-open");
      portal.setAttribute("aria-hidden", "true");
    }
    if (state.activeMenuSelectId) {
      const cfg = IOS_SELECT_MAP[state.activeMenuSelectId];
      const btn = cfg ? $(cfg.btnId) : null;
      if (btn) {
        btn.classList.remove("is-open");
        btn.setAttribute("aria-expanded", "false");
      }
      state.activeMenuSelectId = "";
    }
  }

  function openIosMenu(selectId) {
    const cfg = IOS_SELECT_MAP[selectId];
    const sel = $(selectId);
    const btn = cfg ? $(cfg.btnId) : null;
    const portal = $("iosMenuPortal");
    if (!cfg || !sel || !btn || !portal) return;

    if (state.activeMenuSelectId === selectId) {
      closeIosMenu();
      return;
    }
    closeCalendarPopover();
    closeIosMenu();

    const checkSvg = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
    const htmlParts = [];
    Array.from(sel.options).forEach((opt) => {
      const isSel = opt.value === sel.value;
      const dot = opt.dataset.dot || "";
      const sub = opt.dataset.sub || "";
      htmlParts.push(`
        <button type="button" class="ios-menu-item ${isSel ? "is-selected" : ""}" role="option" aria-selected="${isSel ? "true" : "false"}" data-value="${escapeHtml(opt.value)}">
          <span class="ios-menu-item-main">
            ${dot ? `<span class="ios-menu-dot is-${escapeHtml(dot)}"></span>` : ""}
            <span class="ios-menu-text">${escapeHtml(opt.textContent)}</span>
          </span>
          ${sub ? `<span class="ios-menu-sub">${escapeHtml(sub)}</span>` : ""}
          ${isSel ? `<span class="ios-menu-check" aria-hidden="true">${checkSvg}</span>` : ""}
        </button>
      `);
      if (opt.dataset.dividerAfter === "1") {
        htmlParts.push('<div class="ios-menu-sep" role="separator"></div>');
      }
    });

    portal.innerHTML = `<div class="ios-menu-hover-pill" aria-hidden="true"></div>${htmlParts.join("")}`;

    const rect = btn.getBoundingClientRect();
    const minW = cfg.matchWidth ? Math.max(rect.width, 180) : Math.max(rect.width, 200);
    portal.style.minWidth = `${Math.round(minW)}px`;
    portal.style.width = cfg.matchWidth ? `${Math.round(rect.width)}px` : "auto";
    portal.style.left = "0px";
    portal.style.top = "0px";

    const menuW = portal.offsetWidth;
    const menuH = portal.offsetHeight;
    let left = cfg.align === "right" ? (rect.right - menuW) : rect.left;
    left = Math.max(12, Math.min(window.innerWidth - menuW - 12, left));

    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    const openUp = menuH > spaceBelow && spaceAbove > spaceBelow;
    const top = openUp ? Math.max(12, rect.top - menuH - 6) : (rect.bottom + 6);

    portal.classList.toggle("is-up", openUp);
    portal.style.transformOrigin = `${openUp ? "bottom" : "top"} ${cfg.align === "right" ? "right" : "left"}`;
    portal.style.left = `${Math.round(left)}px`;
    portal.style.top = `${Math.round(top)}px`;
    void portal.offsetWidth;
    portal.classList.add("is-open");
    portal.setAttribute("aria-hidden", "false");

    btn.classList.add("is-open");
    btn.setAttribute("aria-expanded", "true");
    state.activeMenuSelectId = selectId;
  }

  Object.keys(IOS_SELECT_MAP).forEach((selectId) => {
    const cfg = IOS_SELECT_MAP[selectId];
    $(cfg.btnId)?.addEventListener("click", (e) => {
      e.stopPropagation();
      openIosMenu(selectId);
    });
    $(selectId)?.addEventListener("change", () => syncIosSelect(selectId));
  });

  $("iosMenuPortal")?.addEventListener("pointermove", (e) => {
    const portal = $("iosMenuPortal");
    const hoverPill = portal?.querySelector(":scope > .ios-menu-hover-pill");
    const item = e.target.closest?.(".ios-menu-item");
    if (!hoverPill) return;
    if (!item || item.classList.contains("is-selected")) {
      hoverPill.style.opacity = "0";
      return;
    }
    hoverPill.style.height = `${item.offsetHeight}px`;
    hoverPill.style.transform = `translate3d(0, ${item.offsetTop}px, 0)`;
    hoverPill.style.opacity = "1";
  });

  $("iosMenuPortal")?.addEventListener("pointerleave", () => {
    const hoverPill = $("iosMenuPortal")?.querySelector(":scope > .ios-menu-hover-pill");
    if (hoverPill) hoverPill.style.opacity = "0";
  });

  $("iosMenuPortal")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const item = e.target.closest(".ios-menu-item");
    if (!item || !state.activeMenuSelectId) return;
    const selectId = state.activeMenuSelectId;
    const sel = $(selectId);
    const val = item.dataset.value;
    closeIosMenu();
    if (sel && sel.value !== val) {
      sel.value = val;
      syncIosSelect(selectId);
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    } else if (sel) {
      syncIosSelect(selectId);
    }
  });

  function openCalendarPopover() {
    closeIosMenu();
    const pop = $("iosCalendarPopover");
    const trig = $("dayPickerTrigger");
    if (!pop || !trig) return;
    const baseStr = state.selectedDay || state.dashboard?.available_date_bounds?.max_day || todayLocalIso();
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(baseStr);
    if (m) {
      state.calYear = Number(m[1]);
      state.calMonth = Number(m[2]) - 1;
    }
    const rect = trig.getBoundingClientRect();
    const spaceAbove = rect.top;
    const spaceBelow = window.innerHeight - rect.bottom;
    pop.classList.toggle("is-below", spaceBelow >= 300 && spaceAbove < 300);
    renderCalendarPopover();
    void pop.offsetWidth;
    pop.classList.add("is-open");
    pop.setAttribute("aria-hidden", "false");
    trig.setAttribute("aria-expanded", "true");
    state.calOpen = true;
  }

  function closeCalendarPopover() {
    const pop = $("iosCalendarPopover");
    const trig = $("dayPickerTrigger");
    if (pop) {
      pop.classList.remove("is-open");
      pop.setAttribute("aria-hidden", "true");
    }
    if (trig) trig.setAttribute("aria-expanded", "false");
    state.calOpen = false;
  }

  function modelDotColor(name) {
    const s = String(name || "").toLowerCase();
    if (s.includes("hydrogen")) return "var(--teal)";
    if (s.includes("helium")) return "var(--green)";
    if (s.includes("neon")) return "var(--blue)";
    if (s.includes("carbon")) return "var(--purple)";
    return "var(--orange)";
  }

  function buildQuotaBarsHtml(snap, g5Rem, gwRem, g5Cd, gwCd, amber5h) {
    const g5Pct = g5Rem != null ? Math.max(0, Math.min(100, g5Rem * 100)) : 0;
    const gwPct = gwRem != null ? Math.max(0, Math.min(100, gwRem * 100)) : 0;
    return `
      <div class="quota-bars">
        <div class="quota-row">
          <div class="quota-row-head">
            <span class="quota-label">Gemini 5h 池 <span class="quota-pct">${fmtPct(g5Rem)}</span></span>
            <span class="quota-countdown ${amber5h ? "is-amber" : ""}" data-countdown-iso="${g5Cd.active ? escapeHtml(snap?.gemini_5h_reset || "") : ""}">${escapeHtml(g5Cd.text)}</span>
          </div>
          <div class="bar-track"><div class="bar-fill ${g5Pct < 20 && snap ? "fill-low" : "fill-5h"}" style="width:${g5Pct}%"></div></div>
        </div>
        <div class="quota-row">
          <div class="quota-row-head">
            <span class="quota-label">Gemini 周池 <span class="quota-pct">${fmtPct(gwRem)}</span></span>
            <span class="quota-countdown" data-countdown-iso="${gwCd.active ? escapeHtml(snap?.gemini_weekly_reset || "") : ""}">${escapeHtml(gwCd.text)}</span>
          </div>
          <div class="bar-track"><div class="bar-fill ${gwPct < 20 && snap ? "fill-low" : "fill-weekly"}" style="width:${gwPct}%"></div></div>
        </div>
      </div>
    `;
  }

  function toggleAccountScope(accountId) {
    state.selectedAccountIds = (state.selectedAccountIds.length === 1 && state.selectedAccountIds[0] === accountId)
      ? [] : [accountId];
    loadDashboard();
  }

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => {
      el.classList.add("is-leaving");
      setTimeout(() => el.remove(), 240);
    }, 3400);
  }

  function accDisplayName(accountId) {
    const acc = (state.dashboard?.accounts || []).find((a) => a.id === accountId);
    return acc?.name || accountId;
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.busy = Boolean(data.busy) || res.status === 409;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function syncRemainingBasisUI(animate = true) {
    document.querySelectorAll("#remainingBasisToggle .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.basis === state.remainingBasis);
    });
    syncSegThumb("remainingBasisToggle", animate);
  }

  let _lastDashboardLoadAt = 0;

  // ---- Dashboard Fetch & Render Pipeline ----
  async function loadDashboard() {
    _lastDashboardLoadAt = Date.now();
    const baselineParam = state.mixBasis === "window" ? "30d" : state.mixBasis;
    const qs = new URLSearchParams({ range: state.timeRange, pool: state.poolGroup, baseline: baselineParam });
    if (state.selectedAccountIds.length > 0) qs.set("accounts", state.selectedAccountIds.join(","));
    if (state.selectedDay) qs.set("day", state.selectedDay);
    try {
      const data = await api(`/api/dashboard?${qs.toString()}`);
      const validIds = new Set((data.accounts || []).map((a) => a.id));
      state.selectedAccountIds = state.selectedAccountIds.filter((id) => validIds.has(id));
      state.dashboard = data;
      renderAll(data);
    } catch (err) {
      $("daemonLiveDot")?.classList.remove("is-online");
      const statusEl = $("daemonStatusText");
      if (statusEl) {
        statusEl.textContent = "连接失败";
        statusEl.classList.remove("hidden");
      }
      const brand = $("brandStatusArea");
      if (brand) brand.title = `连接失败: ${err.message}`;
    }
  }

  function renderAll(data) {
    renderHeader(data);
    renderScopeSelect(data.accounts || []);
    renderHeroPanel(data);
    renderLocalHostPanel(data.local_host || {}, data.accounts || []);
    renderPoolInsights(data.recommendation || {}, data.stagger_status || {}, data.settings || {}, data.accounts || []);
    renderAccountsGrid(data.accounts || [], data.recommendation || {});
    renderCheckinLogs(data.recent_checkins || []);
    renderBillingMixAndChart(data);
  }

  function renderHeader(data) {
    const sch = data.scheduler || {};
    const running = Boolean(sch.running);
    const pollMin = Math.max(1, Math.round((sch.poll_interval_sec || 300) / 60));
    const accounts = data.accounts || [];
    const enabledCount = accounts.filter((a) => a.enabled).length;
    $("daemonLiveDot")?.classList.toggle("is-online", running);
    const statusEl = $("daemonStatusText");
    if (statusEl) {
      if (running) {
        statusEl.textContent = "";
        statusEl.classList.add("hidden");
      } else {
        statusEl.textContent = "守护未启动";
        statusEl.classList.remove("hidden");
      }
    }
    const brand = $("brandStatusArea");
    if (brand) {
      brand.title = running
        ? `后台运行中 · ${enabledCount}/${accounts.length} 个账号 · 每 ${pollMin} 分钟同步`
        : "后台守护未启动";
    }
    $("globalCheckinToggle").checked = Boolean(data.settings?.global_checkin_enabled);
  }

  function renderScopeSelect(accounts) {
    const sel = $("scopeSelect");
    if (!sel) return;
    const enabledCount = accounts.filter((a) => a.enabled).length;
    const curVal = state.selectedAccountIds.length === 1 ? state.selectedAccountIds[0] : "ALL";
    sel.innerHTML = [
      `<option value="ALL" data-divider-after="${accounts.length ? "1" : "0"}" ${curVal === "ALL" ? "selected" : ""}>全部已启用 (${enabledCount})</option>`,
      ...accounts.map((a) => {
        const label = a.enabled ? a.name : `${a.name} (已停用)`;
        const dot = !a.enabled ? "off"
          : (a.last_sync_status === "error" && a.sync_error_severity !== "transient") ? "err"
          : a.is_local_active ? "blue"
          : a.gemini_5h_active ? "ok" : "warn";
        return `<option value="${escapeHtml(a.id)}" data-dot="${dot}" ${curVal === a.id ? "selected" : ""}>${escapeHtml(label)}</option>`;
      }),
    ].join("");
    syncIosSelect("scopeSelect");
  }

  // ---- Hero Analytics Card ----
  function renderHeroPanel(data) {
    const k = data.kpis || {};
    animateKpi("kpiWeeklyVal", k.weekly_pool_value_usd, (v) => fmtUsd(v));

    const conf = k.confidence || { level: "none", label: "待采集" };
    const badgeEl = $("kpiConfidence");
    badgeEl.textContent = conf.label;
    badgeEl.className = "capsule " + (
      conf.level === "high" ? "capsule-green"
      : conf.level === "medium" ? "capsule-orange"
      : conf.level === "low" ? "capsule-blue"
      : "capsule-muted"
    );
    $("kpiCalibHint").textContent =
      data.calibration_mode === "delta" ? "多快照扣减校准"
      : data.calibration_mode === "tier_fallback" ? "按池内已校准 Pro 推算"
      : (k.weekly_pool_value_usd ? "当前周期校准" : "");

    animateKpi("kpiH5Val", k.h5_pool_value_usd, (v) => fmtUsd(v));
    $("kpiRatioSub").textContent = k.ratio_5h_to_weekly != null
      ? `5h / 周扣减比: ${Number(k.ratio_5h_to_weekly).toFixed(2)}×`
      : "5h / 周扣减比: --";

    animateKpi("kpiWindowCost", k.window_cost_usd, (v) => fmtUsd(v));
    const wDed = Number(k.window_weekly_deduction_pct || 0).toFixed(1).replace(/\.0$/, "");
    const h5Ded = Number(k.window_h5_deduction_pct || 0).toFixed(1).replace(/\.0$/, "");
    const turnsStr = Number(k.window_turns || 0).toLocaleString("en-US");
    const dedPrefix = ["bootstrap", "tier_fallback"].includes(data.calibration_mode) && !["current_cycle", "current_5h"].includes(data.time_range)
      ? "当期" : "";
    $("kpiWindowSub").textContent = `${dedPrefix}周 -${wDed}% · 5h -${h5Ded}% · ${turnsStr} 轮`;

    animateKpi("kpiCacheHit", k.cache_hit_rate_pct, (v) => `${Number(v).toFixed(1)}%`);
    const srcLabels = {
      self_recent: `参考本号近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      local_recent: `参考本机号近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      pool_recent: `参考全池近 14 天实测 (${fmtTokensCN(k.structure_tokens)})`,
      pool_measured: `参考全池实测结构 (${fmtTokensCN(k.structure_tokens)})`,
      preset: "基准预设 (尚无对话日志)",
    };
    $("kpiStructureSub").textContent = k.structure_measured
      ? `实测结构 (${fmtTokensCN(k.total_tokens)})`
      : (srcLabels[k.structure_source] || "基准预设 (尚无对话日志)");

    const isWeeklyRem = state.remainingBasis === "weekly";
    const useBaselineMix = state.mixBasis !== "window" && (data.capacity_table_baseline || []).length > 0;
    const remSum = isWeeklyRem ? Number(k.scope_weekly_rem_sum ?? 0) : Number(k.scope_h5_rem_sum ?? 0);
    const remPctStr = Number(k.active_snap_accounts || 0) > 0
      ? `${(remSum * 100).toFixed(Number(k.scope_account_count || 1) > 1 ? 0 : 1)}%`
      : "--";
    $("remainingColHeader").textContent = isWeeklyRem ? `周池预计剩余 (${remPctStr})` : `5h 池预计剩余 (${remPctStr})`;

    const scopeAccs = (data.accounts || []).filter((a) => (data.scope_account_ids || []).includes(a.id));
    const scopeCount = Number(k.scope_account_count || scopeAccs.length || 0);
    const scopeLabel = (state.selectedAccountIds.length === 1 || scopeCount <= 1) && scopeAccs[0]
      ? scopeAccs[0].name
      : `${scopeCount} 个账号汇总`;
    const mixPct = useBaselineMix
      ? Number(k.baseline_mix?.cache_hit_rate_pct ?? k.cache_hit_rate_pct ?? 0).toFixed(1)
      : Number(k.cache_hit_rate_pct ?? 0).toFixed(1);
    const bLabelMap = {
      local_today: `本机今日均线 ${mixPct}%`, local_3d: `本机3天均线 ${mixPct}%`,
      local_7d: `本机7天均线 ${mixPct}%`, local_30d: `本机30天均线 ${mixPct}%`, local_all: `本机历史均线 ${mixPct}%`,
      self_today: `本号今日均线 ${mixPct}%`, self_3d: `本号3天均线 ${mixPct}%`,
      self_7d: `本号7天均线 ${mixPct}%`, self_30d: `本号30天均线 ${mixPct}%`, self_all: `本号历史均线 ${mixPct}%`,
      pool_today: `今日均线 ${mixPct}%`, pool_3d: `3天均线 ${mixPct}%`,
      pool_7d: `7天均线 ${mixPct}%`, pool_30d: `30天均线 ${mixPct}%`, pool_all: `历史均线 ${mixPct}%`,
      preset: `预设均线 ${mixPct}%`,
    };
    const reqNames = { today: "今日", "3d": "近 3 天", "7d": "近 7 天", "30d": "近 30 天" };
    const bText = bLabelMap[k.baseline_mix?.source] || `均线 ${mixPct}%`;
    const fallbackPrefix = k.baseline_mix?.fallback && reqNames[state.mixBasis]
      ? `${reqNames[state.mixBasis]}样本不足，暂按` : "按";
    $("capacityMixNote").textContent = useBaselineMix
      ? `${scopeLabel} · ${fallbackPrefix}${bText}`
      : `${scopeLabel} · 按当前窗口缓存 ${mixPct}%`;

    const rows = useBaselineMix ? (data.capacity_table_baseline || []) : (data.capacity_table || []);
    $("capacityTableBody").innerHTML = !rows.length
      ? `<tr><td colspan="5" class="empty-cell">暂无模型配置</td></tr>`
      : rows.map((r) => `
          <tr>
            <td class="col-left">
              <span class="model-cell">
                <i class="model-dot" style="background:${modelDotColor(r.family || r.display_name)}"></i>
                <span>${escapeHtml(r.display_name)}</span>
              </span>
            </td>
            <td class="col-right num-muted">$${Number(r.weighted_price_per_1m).toFixed(4)}</td>
            <td class="col-right num-muted">${fmtTokensCN(r.weekly_capacity_tokens)}</td>
            <td class="col-right num-muted">${fmtTokensCN(r.h5_capacity_tokens)}</td>
            <td class="col-right num-bright">${fmtTokensCN(isWeeklyRem ? r.scope_remaining_tokens : r.scope_remaining_h5_tokens)}</td>
          </tr>
        `).join("");
  }

  // ---- Local Host Spotlight (In-Place Animated iOS Battery Rings + Live Bars) ----
  const _RING_R = 27;
  const _RING_CIRC = 2 * Math.PI * _RING_R;

  function buildRingSvg(key, label) {
    return `
      <div class="ring-widget" data-ring="${key}">
        <div class="ring-svg-wrap">
          <svg class="ring-svg" width="68" height="68" viewBox="0 0 68 68" aria-label="${escapeHtml(label)}">
            <circle class="ring-track" cx="34" cy="34" r="${_RING_R}" />
            <circle class="ring-progress" cx="34" cy="34" r="${_RING_R}" stroke="var(--text-3)"
              stroke-dasharray="${_RING_CIRC.toFixed(2)}" stroke-dashoffset="${_RING_CIRC.toFixed(2)}" />
          </svg>
          <div class="ring-center">--</div>
        </div>
        <span class="ring-caption">${escapeHtml(label)}</span>
      </div>
    `;
  }

  function updateRingEl(container, key, pct, hasSnap, baseColor, label) {
    const w = container.querySelector(`.ring-widget[data-ring="${key}"]`);
    if (!w) return;
    const clamped = hasSnap ? Math.max(0, Math.min(100, pct)) : 0;
    const stroke = !hasSnap ? "var(--text-3)" : clamped < 10 ? "var(--red)" : clamped < 20 ? "var(--orange)" : baseColor;
    const txt = hasSnap ? `${Math.round(clamped)}%` : "--";
    const circEl = w.querySelector(".ring-progress");
    const centerEl = w.querySelector(".ring-center");
    const svgEl = w.querySelector(".ring-svg");
    if (circEl) {
      circEl.setAttribute("stroke", stroke);
      circEl.setAttribute("stroke-dashoffset", (_RING_CIRC * (1 - clamped / 100)).toFixed(2));
    }
    if (centerEl) centerEl.textContent = txt;
    if (svgEl) svgEl.setAttribute("aria-label", `${label} ${txt}`);
  }

  function renderLocalHostPanel(lh, accounts) {
    const methodLabels = {
      email: "邮箱自动识别", fingerprint_auto: "指纹自动匹配",
      manual: "已确认归属", initial: "初始归属", suspect: "疑似切号 · 待确认",
    };
    const suspect = Boolean(lh.switch_suspected);
    const pill = $("localMatchPill");
    pill.textContent = suspect ? "检测到疑似切号 · 待确认" : (methodLabels[lh.match_method] || "本机已连接");
    pill.className = `capsule ${suspect ? "capsule-orange" : "capsule-blue"}`;

    $("localBindSelect").innerHTML = accounts.map((a) => {
      const masked = a.email ? maskEmail(a.email) : "";
      const display = masked ? `${a.name} (${masked})` : a.name;
      const dot = !a.enabled ? "off" : a.id === lh.active_account_id ? "blue" : "ok";
      return `<option value="${escapeHtml(a.id)}" data-dot="${dot}" data-sub="${escapeHtml(masked)}" data-display="${escapeHtml(display)}" ${a.id === lh.active_account_id ? "selected" : ""}>${escapeHtml(a.name)}</option>`;
    }).join("");
    syncIosSelect("localBindSelect");

    const card = $("localHostCard");
    card.classList.toggle("is-suspect", suspect);

    const snap = lh.snapshot;
    const g5Rem = snap?.gemini_5h_rem_effective ?? snap?.gemini_5h_rem;
    const gwRem = snap?.gemini_weekly_rem_effective ?? snap?.gemini_weekly_rem;
    const g5Pct = g5Rem != null ? Math.max(0, Math.min(100, g5Rem * 100)) : 0;
    const gwPct = gwRem != null ? Math.max(0, Math.min(100, gwRem * 100)) : 0;
    const g5Cd = snap ? fmtCountdown(snap.gemini_5h_reset, g5Rem) : { active: false, text: "未同步" };
    const gwCd = snap ? fmtCountdown(snap.gemini_weekly_reset, gwRem) : { active: false, text: "未同步" };
    const p3W = snap?.p3_weekly_rem != null ? fmtPct(snap.p3_weekly_rem, 0) : "--";
    const p35 = snap?.p3_5h_rem != null ? fmtPct(snap.p3_5h_rem, 0) : "--";
    const hasErr = lh.last_sync_status === "error" && lh.last_sync_error;
    const modeSig = suspect ? "suspect" : "normal";
    const firstBuild = state.localCardMode !== modeSig || !card.querySelector(".local-spotlight-grid");

    if (firstBuild) {
      state.localCardMode = modeSig;
      card.innerHTML = `
        <div class="local-switch-slot"></div>
        <div class="local-spotlight-grid">
          <div class="local-id-block"></div>
          <div class="rings-pair">
            ${buildRingSvg("5h", "5h 池")}
            ${buildRingSvg("weekly", "周池")}
          </div>
          <div class="quota-bars">
            <div class="quota-row" data-qrow="5h">
              <div class="quota-row-head">
                <span class="quota-label">Gemini 5h 池 <span class="quota-pct">--</span></span>
                <span class="quota-countdown">未同步</span>
              </div>
              <div class="bar-track"><div class="bar-fill fill-5h" style="width:0%"></div></div>
            </div>
            <div class="quota-row" data-qrow="weekly">
              <div class="quota-row-head">
                <span class="quota-label">Gemini 周池 <span class="quota-pct">--</span></span>
                <span class="quota-countdown">未同步</span>
              </div>
              <div class="bar-track"><div class="bar-fill fill-weekly" style="width:0%"></div></div>
            </div>
          </div>
        </div>
      `;
    }

    const switchSlot = card.querySelector(".local-switch-slot");
    if (switchSlot) {
      switchSlot.innerHTML = suspect ? `
        <div class="switch-alert-box">
          <div class="switch-alert-title">检测到本机可能已切换账号，已暂停写入原账号</div>
          <div class="switch-alert-desc">${escapeHtml(maskEmailsInText(lh.switch_reason || "请确认当前本机登录的是账号池中的哪一个账号："))}</div>
          <div class="switch-quick-btns">
            ${accounts.map((a) =>
              `<button class="pill-btn ${a.id === lh.active_account_id ? "pill-ghost" : "pill-secondary"} pill-sm local-quick-bind-btn" data-id="${escapeHtml(a.id)}">${a.id === lh.active_account_id ? "仍归属 " : "归属为 "}${escapeHtml(a.name)}</button>`
            ).join("")}
          </div>
        </div>
      ` : "";
    }

    const idBlock = card.querySelector(".local-id-block");
    if (idBlock) {
      idBlock.innerHTML = `
        <div class="local-acc-row">
          <span class="status-dot ${hasErr ? "dot-err" : suspect ? "dot-warn" : g5Cd.active ? "dot-ok" : "dot-warn"}"></span>
          <span class="local-acc-name">${escapeHtml(suspect ? "待确认（新登录账号）" : (lh.active_account_name || "未绑定"))}</span>
          <span class="capsule capsule-blue">本机 Windows agy</span>
          ${snap ? `<span class="capsule ${g5Cd.active ? "capsule-green" : "capsule-orange"}">${g5Cd.active ? "5h 周期运行中" : "待 5h 签到"}</span>` : ""}
        </div>
        <div class="local-meta-row">
          <span>${lh.active_account_email ? escapeHtml(maskEmail(lh.active_account_email)) : "未备注邮箱"}</span>
          <span>同步 ${fmtLocalTime(lh.last_sync_at)}</span>
          <span>3P 周 ${p3W} · 5h ${p35}</span>
        </div>
        ${hasErr ? `<div class="acc-error-banner">${escapeHtml(maskEmailsInText(lh.last_sync_error))}</div>` : ""}
      `;
    }

    const applyMeters = () => {
      updateRingEl(card, "5h", g5Pct, Boolean(snap && g5Rem != null), "var(--blue)", "5h 池");
      updateRingEl(card, "weekly", gwPct, Boolean(snap && gwRem != null), "var(--green)", "周池");
      const r5 = card.querySelector('.quota-row[data-qrow="5h"]');
      if (r5) {
        r5.querySelector(".quota-pct").textContent = fmtPct(g5Rem);
        const cd5 = r5.querySelector(".quota-countdown");
        cd5.textContent = g5Cd.text;
        cd5.classList.toggle("is-amber", Boolean(!g5Cd.active && snap));
        cd5.dataset.countdownIso = g5Cd.active ? (snap?.gemini_5h_reset || "") : "";
        const bf5 = r5.querySelector(".bar-fill");
        bf5.className = `bar-fill ${g5Pct < 20 && snap ? "fill-low" : "fill-5h"}`;
        bf5.style.width = `${g5Pct}%`;
      }
      const rw = card.querySelector('.quota-row[data-qrow="weekly"]');
      if (rw) {
        rw.querySelector(".quota-pct").textContent = fmtPct(gwRem);
        const cdw = rw.querySelector(".quota-countdown");
        cdw.textContent = gwCd.text;
        cdw.dataset.countdownIso = gwCd.active ? (snap?.gemini_weekly_reset || "") : "";
        const bfw = rw.querySelector(".bar-fill");
        bfw.className = `bar-fill ${gwPct < 20 && snap ? "fill-low" : "fill-weekly"}`;
        bfw.style.width = `${gwPct}%`;
      }
    };

    if (firstBuild) {
      requestAnimationFrame(() => requestAnimationFrame(applyMeters));
    } else {
      applyMeters();
    }
  }

  // ---- Pool Insights + Live 5-Hour Stagger Clock Timeline ----
  function renderPoolInsights(rec, stag, settings, accounts = []) {
    const enabledCount = accounts.filter((a) => a.enabled).length;
    const singleMode = enabledCount <= 1;
    const checkinOn = Boolean(settings?.global_checkin_enabled);
    let recHtml = singleMode
      ? `<span class="insight-rec"><span class="insight-accent">✦ 单号模式</span> · ${checkinOn ? "5h 自动签到守护运行中" : "5h 自动签到已暂停"}，可随时在右上角添加更多账号</span>`
      : `<span class="insight-rec"><span class="insight-accent">✦ 切号推荐</span> · 同步 2 个以上账号后自动计算最优消耗顺序</span>`;
    if (!singleMode && rec.best_next_switch) {
      recHtml = `<span class="insight-rec"><span class="insight-accent">✦ 推荐下个切入</span> · <strong>${escapeHtml(rec.best_next_switch.account_name)}</strong>（${escapeHtml(rec.best_next_switch.reason)}）</span>`;
    } else if (!singleMode && rec.best_overall) {
      recHtml = `<span class="insight-rec"><span class="insight-accent">✦ 当前最优</span> · <strong>${escapeHtml(rec.best_overall.account_name)}</strong>（${escapeHtml(rec.best_overall.reason)}）</span>`;
    }

    const tags = [];
    if (!singleMode) {
      if (stag.enabled) {
        if (stag.clustered) {
          tags.push(`<span class="capsule capsule-orange">周期偏聚拢 · ${escapeHtml((stag.clustered_pair || []).join(" & "))} 仅差 ${stag.min_gap_min}m</span>`);
        } else if (stag.min_gap_min != null) {
          tags.push(`<span class="capsule capsule-green">错峰健康 · 最小间距 ${stag.min_gap_min}m</span>`);
        } else {
          tags.push(`<span class="capsule capsule-green">自动错峰 ≥${stag.target_gap_min || 60}m</span>`);
        }
      } else {
        tags.push(`<span class="capsule capsule-muted">错峰已关闭</span>`);
      }
    }
    if (stag.quiet_hours_active) {
      tags.push(`<span class="capsule capsule-orange">静音暂停中 (${escapeHtml(settings.quiet_hours_start)}–${escapeHtml(settings.quiet_hours_end)})</span>`);
    } else if (settings.quiet_hours_enabled) {
      tags.push(`<span class="capsule capsule-muted">静音 ${escapeHtml(settings.quiet_hours_start)}–${escapeHtml(settings.quiet_hours_end)}</span>`);
    }
    const minWk = Number(settings.checkin_min_weekly_pct ?? 5);
    if (minWk > 0) tags.push(`<span class="capsule capsule-muted">周池 ≤${minWk}% 停签保护</span>`);

    const slots = Array.isArray(stag.timeline_slots) ? stag.timeline_slots : [];
    let clockHtml = "";
    if (slots.length > 0) {
      const ticks = [0, 1, 2, 3, 4, 5].map((h) =>
        `<div class="stagger-tick" style="left:${h * 20}%"><span class="stagger-tick-mark"></span><span class="stagger-tick-label">${h}h</span></div>`
      ).join("");

      let lastPct = -99;
      let laneLow = false;
      const nodesHtml = slots.map((slot) => {
        const pos = Math.max(2, Math.min(98, Number(slot.position_pct || 0)));
        laneLow = (pos - lastPct < 14) ? !laneLow : false;
        lastPct = pos;
        const roleCls = slot.is_local_active ? "is-local" : slot.checkin_enabled ? "is-active" : "is-passive";
        const edgeCls = pos < 14 ? "is-edge-left" : pos > 86 ? "is-edge-right" : "";
        const tip = `${slot.account_name} · ${fmtRemMinutesShort(slot.remaining_min)} 后重置 (${fmtLocalHM(slot.reset_at)}) · 5h 余 ${slot.h5_rem_pct}%`;
        return `
          <button type="button" class="stagger-node ${roleCls} ${laneLow ? "is-lane-low" : ""} ${edgeCls}" style="left:${pos}%" data-slot-id="${escapeHtml(slot.account_id)}" title="${escapeHtml(tip)}">
            <span class="stagger-node-dot"></span>
            <span class="stagger-node-tag">${escapeHtml(slot.account_name)} · ${fmtRemMinutesShort(slot.remaining_min)}</span>
          </button>
        `;
      }).join("");

      clockHtml = `
        <div class="stagger-clock">
          <div class="stagger-clock-head">
            <span>5h 周期错峰时钟分布（距离下次重置）</span>
            <span>点击节点可快速筛选统计范围</span>
          </div>
          <div class="stagger-track-stage"><div class="stagger-rail"></div>${ticks}${nodesHtml}</div>
        </div>
      `;
    }

    $("poolInsightBar").innerHTML = `
      <div class="insight-top"><div>${recHtml}</div><div class="insight-tags">${tags.join("")}</div></div>
      ${clockHtml}
    `;
  }

  // ---- Pro Account Pool Bento Cards ----
  function renderAccountsGrid(accounts, rec = {}) {
    const bestNextId = rec?.best_next_switch?.account_id || "";
    const enabled = accounts.filter((a) => a.enabled);
    const withSnap = enabled.filter((a) => a.snapshot);
    const proSnaps = withSnap.filter((a) => !a.no_5h_pool);
    const sumSnaps = proSnaps.length > 0 ? proSnaps : withSnap;
    const proEnabledCount = enabled.filter((a) => !a.no_5h_pool).length || enabled.length;
    const totalWRem = sumSnaps.reduce((s, a) => s + Number(a.snapshot.gemini_weekly_rem_effective ?? a.snapshot.gemini_weekly_rem ?? 0), 0);
    const totalH5Rem = sumSnaps.reduce((s, a) => s + Number(a.snapshot.gemini_5h_rem_effective ?? a.snapshot.gemini_5h_rem ?? 0), 0);
    const active5hCount = sumSnaps.filter((a) => a.gemini_5h_active).length;
    const remoteCount = enabled.filter((a) => a.has_remote_node).length;

    const multiAcc = enabled.length > 1;
    $("fleetSummaryPills").innerHTML = `
      ${multiAcc ? `<span class="summary-pill">快照 <strong>${withSnap.length}/${enabled.length}</strong></span>` : ""}
      <span class="summary-pill">${multiAcc ? "Pro 周池汇总" : "周池"} <strong>${(totalWRem * 100).toFixed(0)}%</strong>${multiAcc ? `/${proEnabledCount * 100}%` : ""}</span>
      <span class="summary-pill">${multiAcc ? "5h 汇总" : "5h 池"} <strong>${(totalH5Rem * 100).toFixed(0)}%</strong>${multiAcc ? `/${proEnabledCount * 100}%` : ""}</span>
      ${multiAcc ? `<span class="summary-pill">5h 运行 <strong>${active5hCount}/${proEnabledCount}</strong></span>` : ""}
      ${(remoteCount > 0 || multiAcc) ? `<span class="summary-pill">独立节点 <strong>${remoteCount}/${enabled.length}</strong></span>` : ""}
    `;

    const transportNames = {
      local_only: "纯本机", instabox: "InstaBox", wsl: "WSL",
      ssh: "SSH VPS", docker: "Docker", http_pull: "HTTP Pull", http_push: "HTTP Push",
    };

    $("accountsGrid").innerHTML = accounts.map((acc) => {
      const snap = acc.snapshot;
      const no5hPool = Boolean(acc.no_5h_pool);
      const g5Rem = snap?.gemini_5h_rem_effective ?? snap?.gemini_5h_rem;
      const gwRem = snap?.gemini_weekly_rem_effective ?? snap?.gemini_weekly_rem;
      const g5Cd = no5hPool
        ? { active: false, text: "无 5h 池（可能已退回免费版）" }
        : (snap ? fmtCountdown(snap.gemini_5h_reset, g5Rem) : { active: false, text: "暂无快照" });
      const gwCd = snap ? fmtCountdown(snap.gemini_weekly_reset, gwRem) : { active: false, text: "暂无快照" };

      const isLocal = Boolean(acc.is_local_active);
      const canOp = Boolean(acc.can_operate_now);
      const isScoped = state.selectedAccountIds.length === 1 && state.selectedAccountIds[0] === acc.id;
      const hasErr = acc.last_sync_status === "error" && acc.last_sync_error;
      const isTransientErr = hasErr && acc.sync_error_severity === "transient";
      const staggerHM = acc.stagger_wait_until ? fmtLocalHM(acc.stagger_wait_until) : "";
      const needsCheckin = acc.enabled && snap && !no5hPool && !g5Cd.active && !staggerHM;

      let dotClass = "dot-off";
      let statePill = `<span class="capsule capsule-muted">已停用</span>`;
      if (acc.enabled) {
        if (acc.last_sync_status === "syncing") {
          dotClass = "dot-warn";
          statePill = `<span class="capsule capsule-blue">同步中...</span>`;
        } else if (isTransientErr) {
          dotClass = "dot-warn";
          statePill = `<span class="capsule capsule-orange">网络波动 · 重连中</span>`;
        } else if (hasErr) {
          dotClass = "dot-err";
          statePill = `<span class="capsule capsule-red">同步异常</span>`;
        } else if (no5hPool) {
          dotClass = "dot-warn";
          statePill = `<span class="capsule capsule-orange">无 5h 池 · 疑似掉 Pro</span>`;
        } else if (isLocal) {
          dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
          statePill = `<span class="capsule capsule-blue">● 本机使用中</span>`;
        } else if (staggerHM) {
          dotClass = "dot-warn";
          statePill = `<span class="capsule capsule-indigo">错峰等待 · 预计 ${escapeHtml(staggerHM)}</span>`;
        } else if (acc.has_remote_node && snap) {
          dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
          statePill = g5Cd.active ? `<span class="capsule capsule-green">后台在线</span>` : `<span class="capsule capsule-orange">待补签</span>`;
        } else if (snap) {
          dotClass = g5Cd.active ? "dot-ok" : "dot-warn";
          statePill = g5Cd.active ? `<span class="capsule capsule-muted">缓存推算</span>` : `<span class="capsule capsule-orange">待补签</span>`;
        } else {
          statePill = `<span class="capsule capsule-muted">待同步</span>`;
        }
      }

      const p3W = snap?.p3_weekly_rem != null ? fmtPct(snap.p3_weekly_rem, 0) : "--";
      const p35 = snap?.p3_5h_rem != null ? fmtPct(snap.p3_5h_rem, 0) : "--";
      const rangeCost = fmtUsd(acc.range_stats?.cost_usd || 0);
      const rangeTurns = Number(acc.range_stats?.turns || 0).toLocaleString("en-US");

      return `
        <article class="account-card ${isLocal ? "local-active-card" : ""} ${isScoped ? "is-scoped" : ""} ${needsCheckin && !isLocal ? "needs-checkin" : ""} ${!acc.enabled ? "disabled-card" : ""}" data-account-id="${escapeHtml(acc.id)}">
          <div class="acc-top">
            <div class="acc-header-click" data-scope-id="${escapeHtml(acc.id)}" title="${isScoped ? "点击恢复查看全池范围" : "点击仅按此账号筛选统计看板"}">
              <div class="acc-title-wrap">
                <span class="status-dot ${dotClass}"></span>
                <span class="acc-name">${escapeHtml(acc.name)}</span>
                <span class="transport-pill">${escapeHtml(transportNames[acc.transport] || acc.transport)}</span>
                ${acc.id === bestNextId ? `<span class="capsule capsule-indigo">✦ 推荐切入</span>` : ""}
                ${isLocal && staggerHM ? `<span class="capsule capsule-indigo">错峰预计 ${escapeHtml(staggerHM)}</span>` : ""}
                ${Number(acc.consecutive_failures || 0) >= 2 ? `<span class="capsule capsule-red">连续失败 ${acc.consecutive_failures} 次</span>` : ""}
              </div>
              <div class="acc-meta">${acc.email ? escapeHtml(maskEmail(acc.email)) + " · " : ""}同步 ${fmtLocalTime(acc.last_sync_at)}</div>
            </div>
            ${statePill}
          </div>

          ${buildQuotaBarsHtml(snap, g5Rem, gwRem, g5Cd, gwCd, needsCheckin)}

          <div class="acc-secondary-strip">
            <span>3P 周 ${p3W} · 5h ${p35}</span>
            <span>窗口消耗 ${rangeCost} · ${rangeTurns} 轮</span>
          </div>

          ${hasErr ? `<div class="acc-error-banner ${isTransientErr ? "is-warn" : ""}">${isTransientErr ? "暂时无法连接，下轮将自动重试：" : ""}${escapeHtml(maskEmailsInText(acc.last_sync_error))}</div>` : (no5hPool ? `<div class="acc-error-banner is-warn">未检测到 5h 额度池（可能已掉 Pro 订阅退回免费版），已自动屏蔽 5h 签到并不计入 Pro 池剩余汇总。</div>` : "")}

          <div class="acc-actions">
            <label class="acc-switch-wrap ${!acc.enabled || no5hPool ? "is-disabled" : ""}">
              <span class="ios-switch ios-switch-sm ${!acc.enabled || no5hPool ? "is-disabled" : ""}">
                <input type="checkbox" class="acc-auto-toggle" data-id="${escapeHtml(acc.id)}" ${acc.checkin_enabled && !no5hPool ? "checked" : ""} ${!acc.enabled || no5hPool ? "disabled" : ""} />
                <span class="ios-switch-track"></span>
              </span>
              <span>5h 自动签到</span>
            </label>
            <div class="acc-btn-group">
              ${!isLocal ? `<button class="pill-btn pill-ghost pill-sm acc-set-local-btn" data-id="${escapeHtml(acc.id)}" title="标记此号为本机当前登录账号">标记本机在用</button>` : ""}
              <button class="pill-btn pill-secondary pill-sm acc-sync-btn" data-id="${escapeHtml(acc.id)}" ${!canOp ? "disabled" : ""} title="${canOp ? "立即同步此账号" : "未配置后台节点且非本机当前账号"}">同步</button>
              <button class="pill-btn pill-primary pill-sm acc-checkin-btn" data-id="${escapeHtml(acc.id)}" ${!canOp || no5hPool ? "disabled" : ""} title="${no5hPool ? "当前账号无 5h 额度池，已禁止 5h 签到" : (canOp ? "立即用低耗模型触发 5h 重置周期" : "需切到本机或绑定 WSL/SSH 后台节点")}">立即签到</button>
              <button class="pill-btn pill-ghost pill-sm acc-edit-btn" data-id="${escapeHtml(acc.id)}">配置</button>
            </div>
          </div>
        </article>
      `;
    }).join("");
  }

  // ---- iOS Inset Activity Feed (Preserves scrollTop & expanded logs) ----
  function renderCheckinLogs(logs) {
    const list = $("checkinLogsList");
    const prevScroll = list.scrollTop;
    if (!logs.length) {
      list.innerHTML = `<div class="empty-cell">暂无签到记录 — 5h 周期到期后将自动补签，或点击账号卡片「立即签到」</div>`;
      return;
    }

    const icons = {
      ok: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
      err: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
      skip: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><line x1="5" y1="12" x2="19" y2="12"/></svg>',
    };

    list.innerHTML = logs.map((l) => {
      const key = `${l.id || ""}|${l.started_at || ""}|${l.account_id || ""}`;
      const kind = l.status === "success" ? "ok" : l.status === "error" ? "err" : "skip";
      const trig = l.trigger_type === "auto_smart" ? "自动" : l.trigger_type === "manual" ? "手动" : (l.trigger_type || "自动");
      const detail = l.status === "success"
        ? `新周期至 ${fmtLocalTime(l.after_5h_reset)}`
        : maskEmailsInText(l.message || (l.status === "error" ? "签到失败" : "已跳过"));
      const isLong = detail.length > 76;
      const expanded = isLong && state.expandedLogs.has(key);

      return `
        <div class="activity-item">
          <div class="activity-badge is-${kind}" aria-hidden="true">${icons[kind]}</div>
          <div class="activity-main">
            <div class="activity-row-top">
              <div class="activity-who">
                <span class="activity-acc">${escapeHtml(l.account_name || l.account_id)}</span>
                <span class="capsule ${l.trigger_type === "manual" ? "capsule-blue" : "capsule-muted"}">${escapeHtml(trig)}</span>
              </div>
              <span class="activity-time">${fmtLocalTime(l.started_at)}</span>
            </div>
            <div class="activity-meta">${escapeHtml(l.model || "--")} · ${Number(l.tokens_used || 0).toLocaleString("en-US")} tok · ${Number(l.duration_sec || 0).toFixed(1)}s</div>
            <div class="activity-detail ${kind === "err" ? "is-err" : ""} ${isLong ? "is-clamped" : ""} ${expanded ? "is-expanded" : ""}" data-log-key="${escapeHtml(key)}" ${isLong ? 'title="点击展开或收起完整详情"' : ""}>${escapeHtml(detail)}</div>
          </div>
        </div>
      `;
    }).join("");

    list.scrollTop = prevScroll;
  }

  // ---- iOS Storage Bar + Apple Screen-Time Interactive Daily Chart ----
  function renderBillingMixAndChart(data) {
    const k = data.kpis || {};
    const detail = (state.selectedDay && data.day_detail && data.day_detail.day === state.selectedDay)
      ? data.day_detail : null;
    const bounds = data.available_date_bounds || {};
    const today = todayLocalIso();

    const dateLabel = $("spendDateLabel");
    if (dateLabel) dateLabel.textContent = state.selectedDay || "按日查看";
    $("dayPickerTrigger")?.classList.toggle("is-active", Boolean(state.selectedDay));
    $("clearDayBtn")?.classList.toggle("hidden", !state.selectedDay);
    const nextBtn = $("nextDayBtn");
    if (nextBtn) nextBtn.disabled = !state.selectedDay || state.selectedDay >= today;
    const prevBtn = $("prevDayBtn");
    if (prevBtn) prevBtn.disabled = Boolean(bounds.min_day && state.selectedDay && state.selectedDay <= bounds.min_day);
    if (state.calOpen) renderCalendarPopover();

    const mix = detail ? (detail.billing_mix || {}) : (k.billing_mix || {});
    const sCache = Math.max(0, (mix.share_cache || 0) * 100);
    const sInput = Math.max(0, (mix.share_input || 0) * 100);
    const sOutput = Math.max(0, (mix.share_output || 0) * 100);

    const rangeNames = {
      current_5h: "当前 5h", current_cycle: "当前周", "24h": "近 24h",
      "7d": "近 7 天", "30d": "近 30 天", all: "全部记录",
    };
    const rName = rangeNames[data.time_range] || "当前窗口";
    if (detail) {
      $("mixDetailSub").textContent = detail.turns > 0
        ? `${detail.day} · 消耗 ${fmtUsd(detail.cost_usd)} · ${Number(detail.turns).toLocaleString("en-US")} 轮${detail.cache_hit_rate_pct != null ? ` · 缓存命中 ${Number(detail.cache_hit_rate_pct).toFixed(1)}%` : ""}`
        : `${detail.day} · 当日暂无消耗记录`;
    } else {
      $("mixDetailSub").textContent = k.structure_measured
        ? `${rName} · 点击柱条或日历查看单日明细`
        : `${rName}样本不足，结构参考近 14 天实测`;
    }

    const mixBar = $("billingMixBar");
    const segDefs = [
      { key: "cache", cls: "seg-cache", pct: sCache, title: `缓存读取 ${sCache.toFixed(1)}%` },
      { key: "input", cls: "seg-input", pct: sInput, title: `新鲜输入 ${sInput.toFixed(1)}%` },
      { key: "output", cls: "seg-output", pct: sOutput, title: `输出/思考 ${sOutput.toFixed(1)}%` },
    ];
    if (mixBar && mixBar.children.length !== 3) {
      mixBar.innerHTML = segDefs
        .map((s) => `<div class="storage-seg ${s.cls}" data-seg="${s.key}" style="width:0%"></div>`)
        .join("");
      void mixBar.offsetWidth;
    }
    if (mixBar) {
      segDefs.forEach((s) => {
        const segEl = mixBar.querySelector(`[data-seg="${s.key}"]`);
        if (!segEl) return;
        segEl.style.width = s.pct > 0.05 ? `${s.pct.toFixed(2)}%` : "0%";
        segEl.style.minWidth = s.pct > 0.05 ? "3px" : "0";
        segEl.title = s.title;
      });
    }

    $("billingMixLegend").innerHTML = `
      <span class="legend-item"><i class="legend-dot seg-cache"></i>缓存 ${sCache.toFixed(1)}% (${fmtTokensCN(mix.cache_read_tokens || 0)})</span>
      <span class="legend-item"><i class="legend-dot seg-input"></i>输入 ${sInput.toFixed(1)}% (${fmtTokensCN(mix.input_tokens || 0)})</span>
      <span class="legend-item"><i class="legend-dot seg-output"></i>输出 ${sOutput.toFixed(1)}% (${fmtTokensCN(mix.output_tokens || 0)})</span>
    `;

    const series = (detail && Array.isArray(detail.context_series) && detail.context_series.length)
      ? detail.context_series
      : ((data.chart_daily_series && data.chart_daily_series.length) ? data.chart_daily_series : (data.daily_series || []));
    const chartEl = $("dailySpendChart");
    if (!series.length) {
      state.chartSig = "";
      chartEl.innerHTML = `<div class="empty-cell">当前时间窗口暂无消耗日志</div>`;
      chartEl.onmousemove = null;
      chartEl.onmouseleave = null;
      chartEl.onclick = null;
    } else {
      const sliced = series.slice(-14);
      const sig = sliced.map((d) => `${d.day}:${Number(d.cost_usd || 0).toFixed(2)}`).join("|");
      const selDay = state.selectedDay;
      const hasSelInChart = Boolean(selDay && sliced.some((d) => d.day === selDay));
      const sameData = sig === state.chartSig && chartEl.querySelector(".chart-svg");
      const maxCost = Math.max(...sliced.map((d) => Number(d.cost_usd || 0)), 0.01);
      const niceMax = maxCost >= 10 ? Math.ceil(maxCost / 5) * 5 : Math.ceil(maxCost * 2) / 2;
      const w = 480, h = 162, padL = 6, padR = 42, padT = 16, padB = 24;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;
      const step = plotW / sliced.length;
      const barW = Math.max(10, Math.min(24, step * 0.56));
      const labelStride = sliced.length > 10 ? 2 : 1;

      if (!sameData) {
        state.chartSig = sig;
        const gridLines = [0, 0.5, 1].map((ratio) => {
          const gy = padT + plotH * (1 - ratio);
          const lbl = ratio === 0 ? "$0" : fmtUsd(niceMax * ratio, niceMax >= 20 ? 0 : 1);
          return `
            <line x1="${padL}" y1="${gy.toFixed(1)}" x2="${(w - padR).toFixed(1)}" y2="${gy.toFixed(1)}"
              stroke="var(--hairline-strong)" stroke-width="0.7" ${ratio > 0 ? 'stroke-dasharray="3 4"' : ""}/>
            <text x="${(w - padR + 6).toFixed(1)}" y="${(gy + 3.5).toFixed(1)}" fill="var(--text-3)" font-size="9.5" font-family="var(--font-mono)">${lbl}</text>
          `;
        }).join("");

        const barsHtml = sliced.map((d, i) => {
          const val = Number(d.cost_usd || 0);
          const bh = Math.max(4, (val / niceMax) * plotH);
          const cx = padL + i * step + step / 2;
          const x = cx - barW / 2;
          const y = padT + (plotH - bh);
          const rx = Math.min(5, barW / 2);
          const isSel = Boolean(selDay && d.day === selDay);
          const showLbl = isSel || i % labelStride === 0 || i === sliced.length - 1;
          const baseOp = hasSelInChart ? (isSel ? "1" : "0.36") : "0.88";
          const bgOp = isSel ? "0.9" : "0";
          return `
            <g>
              <rect class="chart-col-bg" data-day="${escapeHtml(d.day || "")}" x="${(padL + i * step + 2).toFixed(1)}" y="${padT}" width="${Math.max(4, step - 4).toFixed(1)}" height="${plotH}" rx="6" fill="var(--fill-hover)" opacity="${bgOp}"/>
              <rect class="chart-bar-pill is-entering" style="animation-delay:${i * 18}ms" data-day="${escapeHtml(d.day || "")}" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="${rx.toFixed(1)}" fill="${isSel ? "url(#iosBarGradActive)" : "url(#iosBarGrad)"}" opacity="${baseOp}"/>
              <text class="chart-day-lbl" data-day="${escapeHtml(d.day || "")}" data-default-show="${(i % labelStride === 0 || i === sliced.length - 1) ? "1" : "0"}" x="${cx.toFixed(1)}" y="${(h - 6).toFixed(1)}" text-anchor="middle" fill="${isSel ? "var(--blue)" : "var(--text-3)"}" font-weight="${isSel ? "700" : "400"}" font-size="9.5" font-family="var(--font-mono)" opacity="${showLbl ? "1" : "0"}">${escapeHtml(String(d.day || "").slice(5))}</text>
              <rect class="chart-hit" data-idx="${i}" data-day="${escapeHtml(d.day || "")}" data-cx="${cx.toFixed(1)}" data-y="${y.toFixed(1)}" x="${(padL + i * step).toFixed(1)}" y="${padT}" width="${step.toFixed(1)}" height="${plotH}" fill="transparent"/>
            </g>
          `;
        }).join("");

        chartEl.innerHTML = `
          <svg class="chart-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="每日消耗柱状图">
            <defs>
              <linearGradient id="iosBarGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="var(--teal)"/>
                <stop offset="100%" stop-color="var(--blue)"/>
              </linearGradient>
              <linearGradient id="iosBarGradActive" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="var(--blue)"/>
                <stop offset="100%" stop-color="var(--indigo)"/>
              </linearGradient>
            </defs>
            ${gridLines}
            ${barsHtml}
          </svg>
          <div class="chart-tooltip" id="chartTooltip" aria-hidden="true"></div>
        `;
      }

      const tooltip = $("chartTooltip");
      const barEls = chartEl.querySelectorAll(".chart-bar-pill");
      const bgEls = chartEl.querySelectorAll(".chart-col-bg");
      const lblEls = chartEl.querySelectorAll(".chart-day-lbl");

      const restoreBars = () => {
        barEls.forEach((b) => {
          const isSel = Boolean(selDay && b.dataset.day === selDay);
          b.setAttribute("fill", isSel ? "url(#iosBarGradActive)" : "url(#iosBarGrad)");
          b.setAttribute("opacity", hasSelInChart ? (isSel ? "1" : "0.36") : "0.88");
        });
        bgEls.forEach((g) => {
          const isSel = Boolean(selDay && g.dataset.day === selDay);
          g.setAttribute("opacity", isSel ? "0.9" : "0");
        });
        lblEls.forEach((t) => {
          const isSel = Boolean(selDay && t.dataset.day === selDay);
          t.setAttribute("fill", isSel ? "var(--blue)" : "var(--text-3)");
          t.setAttribute("font-weight", isSel ? "700" : "400");
          t.setAttribute("opacity", (isSel || t.dataset.defaultShow === "1") ? "1" : "0");
        });
      };
      if (sameData) restoreBars();

      chartEl.onmousemove = (e) => {
        const hit = e.target.closest?.(".chart-hit");
        if (!hit) return;
        const idx = Number(hit.dataset.idx);
        const item = sliced[idx];
        if (!item) return;
        barEls.forEach((b, bi) => {
          const isSel = Boolean(selDay && b.dataset.day === selDay);
          b.setAttribute("opacity", bi === idx || isSel ? "1" : "0.36");
        });
        bgEls.forEach((g, bi) => {
          const isSel = Boolean(selDay && g.dataset.day === selDay);
          g.setAttribute("opacity", bi === idx ? "1" : isSel ? "0.7" : "0");
        });
        const clampedPct = Math.max(18, Math.min(82, (Number(hit.dataset.cx) / w) * 100));
        const yPx = (Number(hit.dataset.y) / h) * chartEl.clientHeight;
        tooltip.innerHTML = `
          <div class="tt-date">${escapeHtml(item.day)}${item.day === selDay ? " · 已选中" : ""}</div>
          <div class="tt-cost">${fmtUsd(item.cost_usd)}</div>
          <div class="tt-meta">${Number(item.turns || 0).toLocaleString("en-US")} 轮 · ${fmtTokensCN(item.total_tokens)} tok</div>
        `;
        tooltip.style.left = `${clampedPct}%`;
        tooltip.style.top = `${Math.max(46, yPx)}px`;
        tooltip.classList.add("is-visible");
      };

      chartEl.onmouseleave = () => {
        tooltip.classList.remove("is-visible");
        restoreBars();
      };

      chartEl.onclick = (e) => {
        const hit = e.target.closest?.(".chart-hit");
        if (!hit || !hit.dataset.day) return;
        setSelectedDay(hit.dataset.day === state.selectedDay ? "" : hit.dataset.day);
      };
    }

    const mb = detail ? (detail.model_breakdown || []) : (data.model_breakdown || []);
    if (!mb.length) {
      $("modelBreakdown").innerHTML = `<div class="empty-cell">${detail ? "当日暂无模型消耗记录" : "当前窗口暂无模型消耗记录"}</div>`;
      return;
    }
    const maxCost = Math.max(...mb.map((m) => Number(m.cost_usd || 0)), 0.0001);
    $("modelBreakdown").innerHTML = mb.map((m) => {
      const tot = Number(m.input_tokens || 0) + Number(m.cache_read_tokens || 0) + Number(m.output_tokens || 0);
      const pct = Math.max(3, Math.min(100, (Number(m.cost_usd || 0) / maxCost) * 100));
      const color = modelDotColor(m.model_family);
      return `
        <div class="mb-item">
          <div class="mb-row">
            <span class="mb-name"><i class="model-dot" style="background:${color}"></i>${escapeHtml(m.model_family)}</span>
            <span class="mb-meta">${fmtUsd(m.cost_usd)} · ${fmtTokensCN(tot)} · ${m.turns} 轮</span>
          </div>
          <div class="mb-bar-track"><div class="mb-bar-fill" style="width:${pct.toFixed(1)}%;background:${color}"></div></div>
        </div>
      `;
    }).join("");
  }

  // ---- Live 1s Countdown Ticker (Paused While Hidden; Skip Unchanged DOM Writes) ----
  function tickCountdowns() {
    if (document.hidden) return;
    document.querySelectorAll("[data-countdown-iso]").forEach((el) => {
      if (!el.dataset.countdownIso) return;
      const next = fmtCountdown(el.dataset.countdownIso).text;
      if (el.textContent !== next) el.textContent = next;
    });
  }
  setInterval(tickCountdowns, 1000);

  // ---- Account Config Sheet ----
  function renderTransportFields(transport, cfg = {}) {
    const box = $("transportFieldsBox");
    if (transport === "local_only" || transport === "local") {
      box.innerHTML = `<div class="transport-tip"><strong>纯本机切换模式</strong>：不绑定独立后台节点。切到本机 Antigravity 时自动更新额度与日志并执行 5h 自动签到；若需<strong>切走本机后仍 24/7 自动签到</strong>，请选择 <code>WSL</code> / <code>SSH</code> / <code>Docker</code>。</div>`;
    } else if (transport === "instabox") {
      box.innerHTML = `
        <div class="form-grid three-col">
          <label class="field"><span>工作机名 (box)</span><input id="cfgIbBox" value="${escapeHtml(cfg.box_name || "")}" placeholder="mybox" /></label>
          <label class="field"><span>WSL 发行版</span><input id="cfgWslDistro" value="${escapeHtml(cfg.wsl_distro || "Ubuntu-24.04")}" /></label>
          <label class="field"><span>WSL 用户</span><input id="cfgWslUser" value="${escapeHtml(cfg.wsl_user || "")}" placeholder="ubuntu" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>WSL 内 ib 路径</span><input id="cfgIbBin" value="${escapeHtml(cfg.ib_bin || "")}" placeholder="/home/ubuntu/.local/bin/ib" /></label>
          <label class="field"><span>远端 HOME</span><input id="cfgRemoteHome" value="${escapeHtml(cfg.remote_home || "/data/home")}" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>远端 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "/data/home/.local/bin/agy")}" /></label>
          <label class="field"><span>远端 brain 目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "/data/home/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">通过 <code>wsl ... ib exec &lt;box&gt;</code> 读取远端工作机的 <code>agy usage --json</code> 与对话日志。</div>
      `;
    } else if (transport === "wsl") {
      box.innerHTML = `
        <div class="form-grid two-col">
          <label class="field"><span>WSL 发行版名称</span><input id="cfgWslDistro" value="${escapeHtml(cfg.wsl_distro || "Ubuntu-24.04")}" /></label>
          <label class="field"><span>隔离 Linux 用户名</span><input id="cfgWslUser" value="${escapeHtml(cfg.wsl_user || "agypro2")}" placeholder="agypro2 / agypro3 / agypro4" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>容器内 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "agy")}" /></label>
          <label class="field"><span>brain 日志目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "~/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">运行 <code>scripts/setup_wsl_nodes.ps1</code> 创建独立用户，再执行 <code>wsl -d Ubuntu-24.04 -u agypro2 -- /usr/local/bin/agy</code> 登录即可。</div>
      `;
    } else if (transport === "ssh") {
      box.innerHTML = `
        <div class="form-grid three-col">
          <label class="field"><span>SSH 主机 / IP</span><input id="cfgSshHost" value="${escapeHtml(cfg.ssh_host || "")}" placeholder="1.2.3.4" /></label>
          <label class="field"><span>端口</span><input id="cfgSshPort" type="number" value="${escapeHtml(cfg.ssh_port || 22)}" /></label>
          <label class="field"><span>SSH 登录用户</span><input id="cfgSshUser" value="${escapeHtml(cfg.ssh_user || "root")}" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>私钥路径 (可选)</span><input id="cfgSshKey" value="${escapeHtml(cfg.ssh_key || "")}" placeholder="~/.ssh/id_ed25519" /></label>
          <label class="field"><span>known_hosts 路径 (可选，填写则严格校验)</span><input id="cfgSshKnownHosts" value="${escapeHtml(cfg.ssh_known_hosts || "")}" placeholder="~/.ssh/known_hosts" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>远端执行用户 (可选)</span><input id="cfgSshRunAs" value="${escapeHtml(cfg.ssh_run_as || "")}" placeholder="例如 botuser（留空同登录用户）" /></label>
          <label class="field"><span>远端 HOME (可选)</span><input id="cfgRemoteHome" value="${escapeHtml(cfg.remote_home || "")}" placeholder="例如 /data/home" /></label>
        </div>
        <div class="form-grid two-col">
          <label class="field"><span>远端 agy 路径</span><input id="cfgAgyBin" value="${escapeHtml(cfg.agy_bin || "agy")}" /></label>
          <label class="field"><span>远端 brain 日志目录</span><input id="cfgBrainDir" value="${escapeHtml(cfg.brain_dir || "~/.gemini/antigravity/brain")}" /></label>
        </div>
        <div class="transport-tip">通过免密 SSH 拉取远端 <code>agy usage --json</code> 与日志；填写执行用户后将自动通过 <code>runuser</code> / <code>sudo -n</code> 切换身份。</div>
      `;
    } else if (transport === "docker") {
      box.innerHTML = `
        <div class="form-grid two-col">
          <label class="field"><span>Docker 容器名</span><input id="cfgDockerContainer" value="${escapeHtml(cfg.docker_container || "agy-pro-2")}" /></label>
          <label class="field"><span>容器用户 (可选)</span><input id="cfgDockerUser" value="${escapeHtml(cfg.docker_user || "")}" /></label>
        </div>
        <div class="transport-tip">配套 <code>docker/docker-compose.yml</code> 一键拉起独立容器，容器内执行 <code>docker exec -it agy-pro-2 agy</code> 登录。</div>
      `;
    } else if (transport === "http_pull") {
      box.innerHTML = `
        <div class="form-grid two-col">
          <label class="field"><span>Agent URL</span><input id="cfgAgentUrl" value="${escapeHtml(cfg.agent_url || "http://127.0.0.1:8791")}" /></label>
          <label class="field"><span>Bearer Token</span><input id="cfgAgentToken" value="${escapeHtml(cfg.agent_token || "")}" /></label>
        </div>
        <div class="transport-tip">在远端节点运行：<code>python3 node_agent.py --serve --host 0.0.0.0 --port 8791 --token YOUR_TOKEN</code></div>
      `;
    } else {
      const hubTok = state.dashboard?.settings?.hub_api_token || "<HUB_TOKEN>";
      const accId = $("accId").value || "pro-4";
      box.innerHTML = `<div class="transport-tip">适合 NAT / 内网机器主动上报。在远端执行：<br/><code>python3 node_agent.py --push --hub http://&lt;本机IP&gt;:8787 --account ${escapeHtml(accId)} --token ${escapeHtml(hubTok)} --auto-checkin</code></div>`;
    }
  }

  function collectTransportConfig(transport) {
    const val = (id, fb = "") => ($(id)?.value ?? fb).trim();
    const excludeBaseline = Boolean($("accExcludeBaseline")?.checked);
    const wrap = (obj) => {
      if (excludeBaseline || transport === "instabox") obj.exclude_from_local_baseline = excludeBaseline;
      return obj;
    };
    if (transport === "local_only" || transport === "local") return wrap({});
    if (transport === "instabox") {
      return wrap({
        box_name: val("cfgIbBox"), wsl_distro: val("cfgWslDistro", "Ubuntu-24.04"), wsl_user: val("cfgWslUser"),
        ib_bin: val("cfgIbBin", "ib"), remote_home: val("cfgRemoteHome", "/data/home"),
        agy_bin: val("cfgAgyBin", "/data/home/.local/bin/agy"), brain_dir: val("cfgBrainDir", "/data/home/.gemini/antigravity/brain"),
      });
    }
    if (transport === "wsl") {
      return wrap({
        wsl_distro: val("cfgWslDistro", "Ubuntu-24.04"), wsl_user: val("cfgWslUser"),
        agy_bin: val("cfgAgyBin", "agy"), brain_dir: val("cfgBrainDir", "~/.gemini/antigravity/brain"),
      });
    }
    if (transport === "ssh") {
      const cfg = {
        ssh_host: val("cfgSshHost"), ssh_port: Number(val("cfgSshPort", "22")) || 22,
        ssh_user: val("cfgSshUser", "root"), ssh_key: val("cfgSshKey"),
        agy_bin: val("cfgAgyBin", "agy"), brain_dir: val("cfgBrainDir", "~/.gemini/antigravity/brain"),
      };
      if (val("cfgSshKnownHosts")) cfg.ssh_known_hosts = val("cfgSshKnownHosts");
      if (val("cfgSshRunAs")) cfg.ssh_run_as = val("cfgSshRunAs");
      if (val("cfgRemoteHome")) cfg.remote_home = val("cfgRemoteHome");
      return wrap(cfg);
    }
    if (transport === "docker") {
      return wrap({ docker_container: val("cfgDockerContainer"), docker_user: val("cfgDockerUser"), agy_bin: "agy", brain_dir: "~/.gemini/antigravity/brain" });
    }
    if (transport === "http_pull") {
      return wrap({ agent_url: val("cfgAgentUrl"), agent_token: val("cfgAgentToken") });
    }
    return wrap({});
  }

  function openAccountModal(acc = null) {
    state.editingAccountId = acc ? acc.id : null;
    $("accountModalTitle").textContent = acc ? `编辑节点 · ${acc.name}` : "添加 Pro 账号节点";
    $("accId").value = acc ? acc.id : "";
    $("accName").value = acc ? acc.name : "";
    $("accEmail").value = acc ? (acc.email || "") : "";
    $("accTransport").value = acc ? (acc.transport === "local" ? "local_only" : acc.transport) : "local_only";
    $("accCheckinModel").value = acc ? (acc.checkin_model || "gemini-4-hydrogen-low") : "gemini-4-hydrogen-low";
    syncIosSelect("accTransport");
    syncIosSelect("accCheckinModel");
    $("accEnabled").checked = acc ? Boolean(acc.enabled) : true;
    $("accCheckinEnabled").checked = acc ? Boolean(acc.checkin_enabled) : true;
    $("accCheckin3pEnabled").checked = acc ? Boolean(acc.checkin_3p_enabled) : false;

    const accCfg = acc?.transport_config || {};
    $("accExcludeBaseline").checked = accCfg.exclude_from_local_baseline !== undefined
      ? Boolean(accCfg.exclude_from_local_baseline) : (acc?.transport === "instabox");
    $("deleteAccountBtn").classList.toggle("hidden", !acc);
    $("testConnResult").classList.add("hidden");
    $("testConnResult").textContent = "";

    renderTransportFields($("accTransport").value, accCfg);
    const bd = $("accountModalBackdrop");
    bd.classList.add("is-open");
    bd.setAttribute("aria-hidden", "false");
  }

  const closeAccountModal = () => {
    closeIosMenu();
    const bd = $("accountModalBackdrop");
    bd.classList.remove("is-open");
    bd.setAttribute("aria-hidden", "true");
  };

  // ---- Tabbed Settings Sheet ----
  function switchSettingsTab(tab, animate = true) {
    closeIosMenu();
    state.settingsTab = tab;
    document.querySelectorAll("#settingsTabs .seg-btn").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("#settingsForm .settings-pane").forEach((pane) => {
      pane.classList.toggle("hidden", pane.dataset.pane !== tab);
    });
    syncSegThumb("settingsTabs", animate);
  }

  async function openSettingsModal() {
    try {
      const [{ settings }, autoRes] = await Promise.all([
        api("/api/settings"),
        api("/api/app/autostart").catch(() => ({ enabled: false })),
      ]);
      $("setPollInterval").value = settings.poll_interval_sec ?? 300;
      $("setJitterMin").value = settings.checkin_jitter_min_sec ?? 30;
      $("setJitterMax").value = settings.checkin_jitter_max_sec ?? 180;
      $("setMinWeeklyPct").value = settings.checkin_min_weekly_pct ?? 5;
      $("setStaggerGap").value = settings.stagger_min_gap_min ?? 60;
      $("setCooldown").value = settings.checkin_cooldown_sec ?? 1800;
      $("setStaggerEnabled").checked = Boolean(settings.stagger_enabled ?? true);
      const pool = Array.isArray(settings.checkin_prompt_pool) && settings.checkin_prompt_pool.length
        ? settings.checkin_prompt_pool : [settings.checkin_prompt || "Reply with OK only."];
      $("setPromptPool").value = pool.join("\n");

      $("setQuietEnabled").checked = Boolean(settings.quiet_hours_enabled);
      $("setQuietStart").value = settings.quiet_hours_start || "01:00";
      $("setQuietEnd").value = settings.quiet_hours_end || "06:00";

      $("setAlertThreshold").value = settings.alert_failure_threshold ?? 3;
      $("setWebhookType").value = settings.alert_webhook_type || "auto";
      syncIosSelect("setWebhookType");
      $("setWebhookUrl").value = settings.alert_webhook_url || "";
      $("setTgChatId").value = settings.alert_telegram_chat_id || "";

      $("setHubToken").value = settings.hub_api_token ?? "";
      $("setAutostart").checked = Boolean(autoRes.enabled);
      $("setPricingJson").value = JSON.stringify(settings.pricing_rules || {}, null, 2);
      $("installStatuslineBtn").textContent = state.dashboard?.local_host?.statusline_installed
        ? "✓ 已启用 agy 邮箱自动上报" : "启用 agy 邮箱自动上报";

      switchSettingsTab(state.settingsTab, false);
      const bd = $("settingsModalBackdrop");
      bd.classList.add("is-open");
      bd.setAttribute("aria-hidden", "false");
      requestAnimationFrame(() => syncSegThumb("settingsTabs", false));
    } catch (err) {
      toast(`加载设置失败: ${err.message}`, "err");
    }
  }

  const closeSettingsModal = () => {
    closeIosMenu();
    const bd = $("settingsModalBackdrop");
    bd.classList.remove("is-open");
    bd.setAttribute("aria-hidden", "true");
  };

  // ---- Delegated Container Events (Zero Listener Churn Across Refreshes) ----
  $("scopeSelect")?.addEventListener("change", (e) => {
    const val = String(e.target.value || "ALL");
    state.selectedAccountIds = val === "ALL" ? [] : [val];
    loadDashboard();
  });

  $("poolInsightBar").addEventListener("click", (e) => {
    const node = e.target.closest(".stagger-node");
    if (node) toggleAccountScope(node.dataset.slotId);
  });

  $("localHostCard").addEventListener("click", async (e) => {
    const btn = e.target.closest(".local-quick-bind-btn");
    if (!btn) return;
    btn.disabled = true;
    try {
      await api("/api/local/bind", { method: "POST", body: JSON.stringify({ account_id: btn.dataset.id, commit_pending: true }) });
      toast(`已将本机当前账号归属至 ${accDisplayName(btn.dataset.id)}`);
      await loadDashboard();
    } catch (err) {
      toast(`归属失败: ${err.message}`, "err");
      btn.disabled = false;
    }
  });

  $("checkinLogsList").addEventListener("click", (e) => {
    const el = e.target.closest(".activity-detail.is-clamped");
    if (!el) return;
    const expanded = el.classList.toggle("is-expanded");
    if (expanded) state.expandedLogs.add(el.dataset.logKey);
    else state.expandedLogs.delete(el.dataset.logKey);
  });

  $("accountsGrid").addEventListener("click", async (e) => {
    const hdr = e.target.closest(".acc-header-click");
    if (hdr) { toggleAccountScope(hdr.dataset.scopeId); return; }

    const editBtn = e.target.closest(".acc-edit-btn");
    if (editBtn) {
      const acc = (state.dashboard?.accounts || []).find((a) => a.id === editBtn.dataset.id);
      if (acc) openAccountModal(acc);
      return;
    }

    const bindBtn = e.target.closest(".acc-set-local-btn");
    if (bindBtn) {
      const id = bindBtn.dataset.id;
      const name = accDisplayName(id);
      bindBtn.disabled = true;
      bindBtn.textContent = "绑定中...";
      try {
        await api("/api/local/bind", { method: "POST", body: JSON.stringify({ account_id: id, commit_pending: true, sync_now: true }) });
        toast(`已将本机当前使用切换为 ${name} 并完成同步`);
      } catch (err) {
        toast(`切换归属失败: ${err.message}`, "err");
      }
      await loadDashboard();
      return;
    }

    const syncBtn = e.target.closest(".acc-sync-btn");
    if (syncBtn && !syncBtn.disabled) {
      const id = syncBtn.dataset.id;
      const name = accDisplayName(id);
      syncBtn.disabled = true;
      syncBtn.textContent = "同步中...";
      try {
        const res = await api(`/api/accounts/${encodeURIComponent(id)}/sync`, { method: "POST" });
        toast(`${name} 同步完成（新增 ${res.new_events || 0} 条日志）`);
      } catch (err) {
        if (err.busy) toast(`${name}：${err.message}`, "info");
        else toast(`${name} 同步失败: ${err.message}`, "err");
      }
      await loadDashboard();
      return;
    }

    const chkBtn = e.target.closest(".acc-checkin-btn");
    if (chkBtn && !chkBtn.disabled) {
      const id = chkBtn.dataset.id;
      const name = accDisplayName(id);
      chkBtn.disabled = true;
      chkBtn.textContent = "签到中...";
      try {
        const res = await api(`/api/accounts/${encodeURIComponent(id)}/checkin`, {
          method: "POST",
          body: JSON.stringify({ pool_group: "gemini", force: true }),
        });
        toast(`${name} 签到成功 · 耗时 ${res.duration_sec}s · 新重置 ${fmtLocalTime(res.after_5h_reset)}`);
      } catch (err) {
        if (err.busy) toast(`${name}：${err.message}`, "info");
        else toast(`${name} 签到失败: ${err.message}`, "err");
      }
      await loadDashboard();
    }
  });

  $("accountsGrid").addEventListener("change", async (e) => {
    const chk = e.target.closest(".acc-auto-toggle");
    if (!chk) return;
    const id = chk.dataset.id;
    const name = accDisplayName(id);
    try {
      await api(`/api/accounts/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ checkin_enabled: chk.checked }) });
      toast(`${name} 自动签到已${chk.checked ? "开启" : "关闭"}`);
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
      chk.checked = !chk.checked;
    }
  });

  // ---- Controls, Sheets & Shortcuts ----
  $("poolChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.poolGroup = btn.dataset.pool;
    document.querySelectorAll("#poolChips .seg-btn").forEach((c) => {
      c.classList.toggle("active", c === btn);
      c.setAttribute("aria-selected", c === btn ? "true" : "false");
    });
    syncSegThumb("poolChips", true);
    loadDashboard();
  });

  $("rangeChips").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.timeRange = btn.dataset.range;
    state.selectedDay = "";
    document.querySelectorAll("#rangeChips .seg-btn").forEach((c) => {
      c.classList.toggle("active", c === btn);
      c.setAttribute("aria-selected", c === btn ? "true" : "false");
    });
    syncSegThumb("rangeChips", true);
    state.remainingBasis = state.timeRange === "current_5h" ? "5h" : "weekly";
    syncRemainingBasisUI(true);
    loadDashboard();
  });

  $("dayPickerTrigger")?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.calOpen) closeCalendarPopover();
    else openCalendarPopover();
  });

  $("calPrevMonth")?.addEventListener("click", (e) => {
    e.stopPropagation();
    state.calMonth -= 1;
    if (state.calMonth < 0) { state.calMonth = 11; state.calYear -= 1; }
    renderCalendarPopover("prev");
  });

  $("calNextMonth")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const todayDate = new Date();
    if (state.calYear > todayDate.getFullYear() || (state.calYear === todayDate.getFullYear() && state.calMonth >= todayDate.getMonth())) return;
    state.calMonth += 1;
    if (state.calMonth > 11) { state.calMonth = 0; state.calYear += 1; }
    renderCalendarPopover("next");
  });

  $("calDaysGrid")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const btn = e.target.closest(".cal-day");
    if (!btn || btn.disabled || !btn.dataset.day) return;
    setSelectedDay(btn.dataset.day);
  });

  $("calTodayBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    setSelectedDay(todayLocalIso());
  });

  $("calClearBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    setSelectedDay("");
  });

  $("iosCalendarPopover")?.addEventListener("click", (e) => e.stopPropagation());

  document.addEventListener("click", () => {
    if (state.calOpen) closeCalendarPopover();
    if (state.activeMenuSelectId) closeIosMenu();
  });

  window.addEventListener("resize", () => {
    if (state.activeMenuSelectId) closeIosMenu();
    if (state.calOpen) closeCalendarPopover();
    syncAllSegThumbs(false);
  });

  window.addEventListener("scroll", (e) => {
    if (state.activeMenuSelectId && e.target !== $("iosMenuPortal")) closeIosMenu();
  }, true);

  $("prevDayBtn")?.addEventListener("click", () => {
    const bounds = state.dashboard?.available_date_bounds || {};
    if (!state.selectedDay) {
      setSelectedDay(bounds.max_day || todayLocalIso());
      return;
    }
    setSelectedDay(shiftDayIso(state.selectedDay, -1));
  });

  $("nextDayBtn")?.addEventListener("click", () => {
    if (!state.selectedDay) return;
    const today = todayLocalIso();
    const next = shiftDayIso(state.selectedDay, 1);
    if (next <= today) setSelectedDay(next);
  });

  $("clearDayBtn")?.addEventListener("click", () => setSelectedDay(""));

  $("mixBasisSelect")?.addEventListener("change", (e) => {
    const val = String(e.target.value || "30d");
    state.mixBasis = VALID_MIX_BASES.has(val) ? val : "30d";
    try { localStorage.setItem(MIX_BASIS_KEY, state.mixBasis); } catch {}
    syncIosSelect("mixBasisSelect");
    if (state.mixBasis === "window") {
      if (state.dashboard) renderHeroPanel(state.dashboard);
    } else {
      loadDashboard();
    }
  });

  $("remainingBasisToggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.remainingBasis = btn.dataset.basis;
    syncRemainingBasisUI(true);
    if (state.dashboard) renderHeroPanel(state.dashboard);
  });

  $("settingsTabs").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (btn) switchSettingsTab(btn.dataset.tab);
  });

  $("globalCheckinToggle").addEventListener("change", async (e) => {
    const checked = e.target.checked;
    try {
      await api("/api/settings", { method: "PUT", body: JSON.stringify({ global_checkin_enabled: checked }) });
      toast(`5h 自动签到已${checked ? "开启" : "暂停"}`);
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
      e.target.checked = !checked;
    }
  });

  $("syncAllBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const icon = $("syncAllIcon");
    btn.disabled = true;
    icon?.classList.add("is-spinning");
    try {
      const res = await api("/api/sync-all", { method: "POST" });
      const results = res.results || [];
      toast(`全部同步完成：${results.filter((r) => r.ok).length}/${results.length} 个节点成功`);
      await loadDashboard();
    } catch (err) {
      toast(`同步失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      icon?.classList.remove("is-spinning");
    }
  });

  $("checkinDormantBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const res = await api("/api/checkin-all", { method: "POST", body: JSON.stringify({ pool_group: "gemini", force: false }) });
      const results = res.results || [];
      toast(`一键补签完成：触发 ${results.filter((r) => r.ok && !r.skipped).length} 个，跳过已激活 ${results.filter((r) => r.skipped).length} 个`);
      await loadDashboard();
    } catch (err) {
      toast(`补签失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  });

  $("themeToggleBtn").addEventListener("click", () => applyTheme(state.theme === "dark" ? "light" : "dark", true, true));

  $("maskEmailBtn").addEventListener("click", () => {
    state.maskEmails = !state.maskEmails;
    try { localStorage.setItem(MASK_KEY, state.maskEmails ? "1" : "0"); } catch {}
    syncMaskEmailUI(true);
    if (state.dashboard) renderAll(state.dashboard);
  });

  $("localBindSelect").addEventListener("change", async (e) => {
    if (!e.target.value) return;
    try {
      await api("/api/local/bind", { method: "POST", body: JSON.stringify({ account_id: e.target.value, commit_pending: true }) });
      toast(`已将本机当前账号归属至 ${accDisplayName(e.target.value)}`);
    } catch (err) {
      toast(`切换归属失败: ${err.message}`, "err");
    }
    await loadDashboard();
  });

  $("localSyncBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "同步中...";
    try {
      const res = await api("/api/local/sync", { method: "POST" });
      if (res.switch_suspected) toast("检测到本机可能已切号，请确认当前归属账号", "err");
      else if (res.auto_switched) toast(`自动识别切号：${res.reason}`);
      else toast(`本机同步完成（归属 ${accDisplayName(res.account_id)}，新增 ${res.new_events || 0} 条日志）`);
    } catch (err) {
      if (err.busy) toast(err.message, "info");
      else toast(`本机同步失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "同步本机";
      await loadDashboard();
    }
  });

  $("localCheckinBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "签到中...";
    try {
      const res = await api("/api/local/checkin", { method: "POST", body: JSON.stringify({ pool_group: "gemini", force: true }) });
      toast(`本机账号签到成功 · 耗时 ${res.duration_sec}s · 新重置 ${fmtLocalTime(res.after_5h_reset)}`);
    } catch (err) {
      if (err.busy) toast(err.message, "info");
      else toast(`本机签到失败: ${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "本机立即签到";
      await loadDashboard();
    }
  });

  $("refreshLogsBtn").addEventListener("click", loadDashboard);
  $("addAccountBtn").addEventListener("click", () => openAccountModal(null));
  $("closeAccountModal").addEventListener("click", closeAccountModal);
  $("openSettingsBtn").addEventListener("click", openSettingsModal);
  $("closeSettingsModal").addEventListener("click", closeSettingsModal);
  $("cancelSettingsBtn").addEventListener("click", closeSettingsModal);
  $("accountModalBackdrop").addEventListener("click", (e) => { if (e.target === e.currentTarget) closeAccountModal(); });
  $("settingsModalBackdrop").addEventListener("click", (e) => { if (e.target === e.currentTarget) closeSettingsModal(); });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (state.activeMenuSelectId) { closeIosMenu(); return; }
      if (state.calOpen) { closeCalendarPopover(); return; }
      if ($("accountModalBackdrop").classList.contains("is-open")) closeAccountModal();
      if ($("settingsModalBackdrop").classList.contains("is-open")) closeSettingsModal();
      return;
    }
    const tag = document.activeElement?.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || document.activeElement?.isContentEditable) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "r" || e.key === "R") {
      e.preventDefault();
      $("syncAllIcon")?.classList.add("is-spinning");
      Promise.resolve(loadDashboard()).finally(() => setTimeout(() => $("syncAllIcon")?.classList.remove("is-spinning"), 350));
    } else if (e.key === "m" || e.key === "M") {
      e.preventDefault();
      $("maskEmailBtn")?.click();
    }
  });

  $("accTransport").addEventListener("change", (e) => {
    renderTransportFields(e.target.value, {});
    if (!state.editingAccountId && e.target.value === "instabox") $("accExcludeBaseline").checked = true;
  });

  $("testConnBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const resBox = $("testConnResult");
    const transport = $("accTransport").value;
    btn.disabled = true;
    btn.textContent = "测试中...";
    resBox.classList.add("hidden");
    try {
      const res = await api("/api/accounts/test-draft", {
        method: "POST",
        body: JSON.stringify({ transport, transport_config: collectTransportConfig(transport) }),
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

  $("accountForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const transport = $("accTransport").value;
    const payload = {
      id: $("accId").value.trim() || undefined,
      name: $("accName").value.trim(),
      email: $("accEmail").value.trim(),
      transport,
      transport_config: collectTransportConfig(transport),
      checkin_model: $("accCheckinModel").value,
      enabled: $("accEnabled").checked,
      checkin_enabled: $("accCheckinEnabled").checked,
      checkin_3p_enabled: $("accCheckin3pEnabled").checked,
    };
    try {
      if (state.editingAccountId) {
        await api(`/api/accounts/${encodeURIComponent(state.editingAccountId)}`, { method: "PUT", body: JSON.stringify(payload) });
      } else {
        await api("/api/accounts", { method: "POST", body: JSON.stringify(payload) });
      }
      closeAccountModal();
      toast("节点配置已保存");
      await loadDashboard();
    } catch (err) {
      toast(`保存失败: ${err.message}`, "err");
    }
  });

  $("deleteAccountBtn").addEventListener("click", async () => {
    if (!state.editingAccountId || !confirm(`确定删除节点 ${state.editingAccountId} 及其历史快照吗？`)) return;
    try {
      await api(`/api/accounts/${encodeURIComponent(state.editingAccountId)}`, { method: "DELETE" });
      closeAccountModal();
      toast("节点已删除");
      await loadDashboard();
    } catch (err) {
      toast(`删除失败: ${err.message}`, "err");
    }
  });

  $("copyHubTokenBtn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("setHubToken").value);
      toast("Token 已复制到剪贴板");
    } catch {
      toast("请手动全选复制", "err");
    }
  });

  $("testWebhookBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "推送中...";
    try {
      const res = await api("/api/alerts/test", {
        method: "POST",
        body: JSON.stringify({
          alert_webhook_url: $("setWebhookUrl").value.trim(),
          alert_webhook_type: $("setWebhookType").value,
          alert_telegram_chat_id: $("setTgChatId").value.trim(),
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

  $("installStatuslineBtn").addEventListener("click", async (e) => {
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

  $("exportBackupBtn").addEventListener("click", () => {
    window.location.href = "/api/export/backup";
    toast("开始下载 JSON 备份文件");
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    let pricingRules;
    try {
      pricingRules = JSON.parse($("setPricingJson").value);
    } catch (err) {
      switchSettingsTab("system");
      $("setPricingJson").focus();
      toast(`定价表 JSON 语法错误: ${err.message}`, "err");
      return;
    }
    const promptLines = $("setPromptPool").value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    try {
      const jMin = Number($("setJitterMin").value) || 0;
      const jMax = Math.max(jMin, Number($("setJitterMax").value) || jMin);
      const res = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          poll_interval_sec: Number($("setPollInterval").value) || 300,
          checkin_after_reset_delay_sec: Math.max(10, jMin),
          checkin_jitter_min_sec: jMin,
          checkin_jitter_max_sec: jMax,
          checkin_min_weekly_pct: Number($("setMinWeeklyPct").value) || 0,
          stagger_enabled: $("setStaggerEnabled").checked,
          stagger_min_gap_min: Number($("setStaggerGap").value) || 60,
          checkin_cooldown_sec: Number($("setCooldown").value) || 1800,
          checkin_prompt: promptLines[0] || "Reply with OK only.",
          checkin_prompt_pool: promptLines.length ? promptLines : ["Reply with OK only."],
          quiet_hours_enabled: $("setQuietEnabled").checked,
          quiet_hours_start: $("setQuietStart").value || "01:00",
          quiet_hours_end: $("setQuietEnd").value || "06:00",
          alert_failure_threshold: Number($("setAlertThreshold").value) || 3,
          alert_webhook_type: $("setWebhookType").value,
          alert_webhook_url: $("setWebhookUrl").value.trim(),
          alert_telegram_chat_id: $("setTgChatId").value.trim(),
          pricing_rules: pricingRules,
        }),
      });
      await api("/api/app/autostart", {
        method: "POST",
        body: JSON.stringify({ enabled: $("setAutostart").checked }),
      }).catch(() => {});
      closeSettingsModal();
      toast(`设置已保存（重算 ${res.recomputed_events || 0} 条日志费用）`);
      await loadDashboard();
    } catch (err) {
      toast(`保存设置失败: ${err.message}`, "err");
    }
  });

  // ---- Boot & Desktop Ready Handshake ----
  applyTheme(state.theme, false, false);
  syncMaskEmailUI();
  if ($("mixBasisSelect")) {
    $("mixBasisSelect").value = state.mixBasis;
    syncIosSelect("mixBasisSelect");
  }
  requestAnimationFrame(() => syncAllSegThumbs(false));
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => syncAllSegThumbs(false));
  }

  let _firstPaintNotified = false;
  function notifyDesktopWindowReady() {
    if (_firstPaintNotified) return;
    _firstPaintNotified = true;
    const callPyReady = () => {
      try { window.pywebview?.api?.on_ready?.(); } catch {}
    };
    const sendReady = () => {
      callPyReady();
      window.addEventListener("pywebviewready", callPyReady, { once: true });
      fetch("/api/window/ready", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => {});
    };
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => requestAnimationFrame(sendReady));
    } else {
      sendReady();
    }
  }

  Promise.resolve(loadDashboard()).finally(notifyDesktopWindowReady);
  setInterval(() => {
    if (!document.hidden) loadDashboard();
  }, 30000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      tickCountdowns();
      if (Date.now() - _lastDashboardLoadAt > 10000) loadDashboard();
    }
  });
})();
