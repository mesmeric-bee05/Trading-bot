(function () {
  "use strict";
  const SYMBOLS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT",
    "ADA/USDT", "AVAX/USDT", "LINK/USDT", "LTC/USDT", "DOT/USDT"];
  const PAGE_TITLES = { research: "Backtest", paper: "Paper trading", markets: "All 10 markets",
    book: "Order book", broker: "Broker & AI", risk: "Risk & audit", account: "Account" };
  let token = null, me = null, connections = [], lastResult = null;
  let bookTimer = null;
  const $ = (id) => document.getElementById(id);
  const curves = { bt: [], paper: [] };

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  let toastTimer = null;
  function toast(msg, isErr) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "toast show" + (isErr ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.className = "toast"; }, 4600);
  }
  function storeToken(t) { try { if (t) sessionStorage.setItem("breezy_token", t); else sessionStorage.removeItem("breezy_token"); } catch (e) {} }
  function setAuthMode(signup) {
    $("reset-form").classList.add("hidden");
    document.querySelector(".auth-tabs").classList.remove("hidden");
    document.querySelectorAll(".auth-tab").forEach((b) => b.classList.toggle("active", (b.getAttribute("data-auth") === "signup") === signup));
    $("login-form").classList.toggle("hidden", signup);
    $("register-form").classList.toggle("hidden", !signup);
    $("auth-title").textContent = signup ? "Create your workspace" : "Welcome back";
    $("auth-sub").textContent = signup ? "One account, one private workspace. Free to start." : "Sign in to your private workspace.";
    $("login-msg").textContent = ""; $("reg-msg").textContent = ""; $("forgot-box").classList.add("hidden");
  }
  document.querySelectorAll(".auth-tab").forEach((btn) => btn.addEventListener("click", () => setAuthMode(btn.getAttribute("data-auth") === "signup")));
  $("forgot-link").addEventListener("click", () => $("forgot-box").classList.toggle("hidden"));
  $("forgot-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("forgot-msg"); msg.className = "msg"; msg.textContent = "";
    const btn = $("forgot-btn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Sending…';
    try {
      const r = await api("/api/v1/auth/forgot", { method: "POST", body: { identifier: $("forgot-id").value.trim() } });
      msg.className = "msg" + (r.sent ? " ok" : "");
      msg.textContent = r.message || "Check your inbox.";
    } catch (e) { msg.textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Send reset link"; }
  });
  let resetToken = null;
  function showReset(token) {
    resetToken = token;
    $("login-view").classList.remove("hidden");
    $("app-view").classList.add("hidden");
    document.querySelector(".auth-tabs").classList.add("hidden");
    $("login-form").classList.add("hidden");
    $("register-form").classList.add("hidden");
    $("reset-form").classList.remove("hidden");
    $("reset-msg").textContent = "";
  }
  $("reset-back").addEventListener("click", () => {
    resetToken = null;
    try { history.replaceState(null, "", location.pathname); } catch (e) {}
    $("reset-form").classList.add("hidden");
    setAuthMode(false);
  });
  $("reset-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("reset-msg"); msg.className = "msg"; msg.textContent = "";
    const p1 = $("reset-pass").value, p2 = $("reset-pass2").value;
    if (p1 !== p2) { msg.textContent = "The two passwords do not match."; return; }
    const btn = $("reset-btn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Saving…';
    try {
      await api("/api/v1/auth/reset", { method: "POST", body: { token: resetToken, new_password: p1 } });
      $("reset-form").reset(); resetToken = null;
      try { history.replaceState(null, "", location.pathname); } catch (e) {}
      $("reset-form").classList.add("hidden");
      setAuthMode(false);
      $("login-msg").className = "msg ok";
      $("login-msg").textContent = "Password changed. Sign in with your new password.";
      toast("Password changed. Sign in now.");
    } catch (e) { msg.textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Set new password"; }
  });

  function resetSessionUI() {
    $("bt-sub").textContent = "Run a backtest to see the equity curve and metrics.";
    $("metric-grid").innerHTML = ""; $("bt-csv").disabled = true; $("bt-title").textContent = "Results";
    $("bt-source-pill").className = "pill"; $("bt-source-pill").textContent = ""; $("bt-note").textContent = "";
    $("asst-status").textContent = ""; $("asst-answer").textContent = ""; $("asst-q").value = "";
    $("paper-metrics").innerHTML = ""; $("paper-fills-body").innerHTML = "";
    $("paper-reject-body").innerHTML = ""; $("paper-positions").innerHTML = "";
    $("paper-sub").textContent = "Run paper trading to see the equity curve, fills and risk rejections.";
    $("paper-note").textContent = ""; $("paper-fills-hint").textContent = "Fills show every simulated execution.";
    $("paper-recon-pill").className = "pill"; $("paper-recon-pill").textContent = "";
    $("paper-audit-pill").className = "pill"; $("paper-audit-pill").textContent = "";
    $("scan-body").innerHTML = '<tr><td colspan="12" class="muted">No scan yet.</td></tr>';
    $("scan-summary").textContent = "Run the test to see each market's backtest and gate verdict.";
    $("scan-note").textContent = ""; $("scan-status").textContent = "";
    $("conn-body").innerHTML = '<tr><td colspan="6" class="muted">Loading…</td></tr>';
    $("verify-result").innerHTML = ""; $("ai-test-result").textContent = "";
    $("book-bids").innerHTML = '<tr><td colspan="3" class="muted">Press “Load order book”.</td></tr>';
    $("book-asks").innerHTML = '<tr><td colspan="3" class="muted">Press “Load order book”.</td></tr>';
    ["book-bid", "book-ask", "book-mid", "book-spread"].forEach((id) => { $(id).textContent = "—"; });
    $("book-pill").className = "pill"; $("book-pill").textContent = "Not loaded"; $("book-status").textContent = "";
    $("book-note").textContent = ""; stopBookAuto();
    $("pw-msg").textContent = ""; $("pw-msg").className = "msg";
    drawCurve("equity-chart", []); drawCurve("paper-chart", []);
  }

  function clearSession(message) {
    token = null; me = null; lastResult = null; connections = []; curves.bt = []; curves.paper = [];
    storeToken(null);
    $("app-view").classList.add("hidden"); $("app-view").classList.remove("nav-open");
    $("login-view").classList.remove("hidden");
    $("login-pass").value = "";
    $("login-msg").textContent = message || "";
    $("login-msg").className = "msg";
    $("reg-msg").textContent = "";
    resetSessionUI();
  }

  async function api(path, opts) {
    opts = opts || {};
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (token) headers["Authorization"] = "Bearer " + token;
    const res = await fetch(path, { method: opts.method || "GET", headers: headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      if (res.status === 401 && token && !opts.keepSession) clearSession("Your session ended. Sign in again.");
      let detail = "HTTP " + res.status;
      if (data && data.detail) {
        if (typeof data.detail === "string") detail = data.detail;
        else if (Array.isArray(data.detail)) detail = data.detail.map((d) => d.msg || "invalid input").join("; ");
        else detail = JSON.stringify(data.detail);
      }
      throw new Error(detail);
    }
    return data;
  }

  function fmt(v, digits) {
    if (v === null || v === undefined || v === "") return "—";
    if (typeof v === "number") { if (!isFinite(v)) return "n/a"; return v.toFixed(digits === undefined ? 2 : digits); }
    return String(v);
  }
  function pct(v) { if (v === null || v === undefined || !isFinite(Number(v))) return "—"; return (Number(v) * 100).toFixed(2) + "%"; }
  function money(v) { if (v === null || v === undefined || !isFinite(Number(v))) return "—"; return "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function price(v) {
    const n = Number(v);
    if (!isFinite(n)) return "—";
    const d = n >= 1000 ? 2 : (n >= 1 ? 4 : 6);
    return n.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  // ---------- charts (with hover tooltip) ----------
  const chartState = {};
  function drawCurve(canvasId, points, hoverIdx) {
    const canvas = $(canvasId);
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(280, rect.width), h = Math.max(200, rect.height);
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!points || points.length < 2) {
      chartState[canvasId] = null;
      ctx.fillStyle = "#94a3b8"; ctx.font = "13px Inter, system-ui, sans-serif";
      ctx.fillText("No equity data yet.", 16, 30);
      return;
    }
    const padL = 66, padR = 16, padT = 16, padB = 28;
    const iw = w - padL - padR, ih = h - padT - padB;
    const vals = points.map((p) => p.v);
    let min = Math.min.apply(null, vals), max = Math.max.apply(null, vals);
    if (min === max) { min -= 1; max += 1; }
    const span = max - min; min -= span * 0.08; max += span * 0.08;
    const x = (i) => padL + (i / (points.length - 1)) * iw;
    const y = (v) => padT + (1 - (v - min) / (max - min)) * ih;
    chartState[canvasId] = { x, y, padL, padR, padT, padB, w, h, points, min, max };

    ctx.font = "11px Inter, system-ui, sans-serif";
    ctx.strokeStyle = "rgba(31,44,74,.9)"; ctx.lineWidth = 1;
    for (let g = 0; g <= 4; g++) {
      const gv = min + ((max - min) * g) / 4;
      const gy = y(gv);
      ctx.fillStyle = "#94a3b8";
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(w - padR, gy); ctx.stroke();
      ctx.fillText("$" + gv.toFixed(gv >= 1000 ? 0 : 2), 8, gy + 4);
    }
    const labels = [0, Math.floor((points.length - 1) / 2), points.length - 1];
    labels.forEach((idx, k) => {
      const txt = (points[idx].t || "").slice(0, 10);
      ctx.textAlign = k === 0 ? "left" : (k === 2 ? "right" : "center");
      ctx.fillText(txt, x(idx), h - 8);
    });
    ctx.textAlign = "left";

    const first = y(points[0].v);
    const grad = ctx.createLinearGradient(0, padT, 0, h - padB);
    grad.addColorStop(0, "rgba(34,197,94,.30)"); grad.addColorStop(1, "rgba(34,197,94,0)");
    ctx.beginPath(); ctx.moveTo(x(0), h - padB);
    for (let i = 0; i < points.length; i++) ctx.lineTo(x(i), y(points[i].v));
    ctx.lineTo(x(points.length - 1), h - padB); ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();

    ctx.beginPath();
    for (let j = 0; j < points.length; j++) { if (j === 0) ctx.moveTo(x(j), y(points[j].v)); else ctx.lineTo(x(j), y(points[j].v)); }
    ctx.strokeStyle = "#22c55e"; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.stroke();

    ctx.beginPath(); ctx.setLineDash([4, 4]); ctx.moveTo(padL, first); ctx.lineTo(w - padR, first);
    ctx.strokeStyle = "rgba(148,163,184,.45)"; ctx.lineWidth = 1; ctx.stroke(); ctx.setLineDash([]);

    if (hoverIdx !== undefined && hoverIdx !== null && points[hoverIdx]) {
      const hx = x(hoverIdx), hy = y(points[hoverIdx].v);
      ctx.strokeStyle = "rgba(148,163,184,.5)"; ctx.beginPath(); ctx.moveTo(hx, padT); ctx.lineTo(hx, h - padB); ctx.stroke();
      ctx.fillStyle = "#0b1224"; ctx.strokeStyle = "#22c55e"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(hx, hy, 4.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      const label = (points[hoverIdx].t || "").slice(0, 10) + "  ·  $" + Number(points[hoverIdx].v).toFixed(2);
      ctx.font = "12px Inter, system-ui, sans-serif";
      const tw = ctx.measureText(label).width + 16;
      let bx = Math.min(Math.max(hx - tw / 2, padL), w - padR - tw);
      const by = Math.max(padT + 2, hy - 34);
      ctx.fillStyle = "rgba(16,26,51,.96)"; ctx.strokeStyle = "rgba(56,189,248,.45)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.roundRect ? ctx.roundRect(bx, by, tw, 24, 7) : ctx.rect(bx, by, tw, 24);
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = "#e2e8f0"; ctx.fillText(label, bx + 8, by + 16);
    }
  }
  function bindHover(canvasId, getPoints) {
    const canvas = $(canvasId);
    if (!canvas) return;
    canvas.addEventListener("mousemove", (ev) => {
      const st = chartState[canvasId]; const points = getPoints();
      if (!st || !points || points.length < 2) return;
      const r = canvas.getBoundingClientRect();
      const rel = (ev.clientX - r.left - st.padL) / (st.w - st.padL - st.padR);
      const idx = Math.max(0, Math.min(points.length - 1, Math.round(rel * (points.length - 1))));
      drawCurve(canvasId, points, idx);
    });
    canvas.addEventListener("mouseleave", () => { const p = getPoints(); if (p && p.length) drawCurve(canvasId, p); });
  }
  window.addEventListener("resize", () => {
    if (curves.bt.length) drawCurve("equity-chart", curves.bt);
    if (curves.paper.length) drawCurve("paper-chart", curves.paper);
  });

  // ---------- auth ----------
  $("login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("login-msg"); msg.className = "msg"; msg.textContent = "";
    const btn = $("login-btn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Signing in…';
    try {
      const res = await api("/api/v1/auth/login", { method: "POST", body: { username: $("login-user").value.trim(), password: $("login-pass").value } });
      token = res.access_token; storeToken(token);
      await enterApp();
      $("login-pass").value = "";
    } catch (e) {
      msg.textContent = e.message === "invalid credentials" ? "Wrong username, email or password." : e.message;
    } finally { btn.disabled = false; btn.textContent = "Sign in"; }
  });

  $("register-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("reg-msg"); msg.className = "msg"; msg.textContent = "";
    const p1 = $("reg-pass").value, p2 = $("reg-pass2").value;
    if (p1 !== p2) { msg.textContent = "The two passwords do not match."; return; }
    const btn = $("reg-btn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Creating account…';
    try {
      const res = await api("/api/v1/auth/register", { method: "POST", body: { username: $("reg-name").value.trim(), email: $("reg-email").value.trim(), password: p1 } });
      token = res.access_token; storeToken(token);
      $("register-form").reset();
      await enterApp();
      toast("Account created. Welcome to your private workspace.");
    } catch (e) { msg.textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Create account"; }
  });

  $("logout-btn").addEventListener("click", () => {
    clearSession("");
    setAuthMode(false);
  });

  // ---------- navigation ----------
  function showTab(name) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.getAttribute("data-tab") === name));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.getAttribute("data-panel") !== name));
    $("page-title").textContent = PAGE_TITLES[name] || "Dashboard";
    $("app-view").classList.remove("nav-open");
    if (name === "research" && curves.bt.length) drawCurve("equity-chart", curves.bt);
    if (name === "paper" && curves.paper.length) drawCurve("paper-chart", curves.paper);
    if (name !== "book" && window.BZ2) window.BZ2.stopBookAuto();
    if (name === "book" && window.BZ2) window.BZ2.ensureBook();
  }
  $("app-tabs").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".tab-btn");
    if (btn) showTab(btn.getAttribute("data-tab"));
  });
  $("menu-btn").addEventListener("click", () => $("app-view").classList.add("nav-open"));
  $("nav-backdrop").addEventListener("click", () => $("app-view").classList.remove("nav-open"));

  // ---------- data loading ----------
  async function loadPolicy() {
    const p = await api("/api/v1/risk/policy");
    const rows = [
      ["Allowed symbols", (p.allowed_symbols || []).join(", ")],
      ["Allowed venues", (p.allowed_venues || []).join(", ")],
      ["Max order notional (USDT)", p.max_order_notional],
      ["Min order notional (USDT)", p.min_order_notional],
      ["Price collar", p.price_collar_pct + "%"],
      ["Max position per symbol (USDT)", p.max_position_notional_per_symbol],
      ["Max gross exposure (USDT)", p.max_gross_exposure],
      ["Max exposure vs equity", p.max_position_pct_equity + "%"],
      ["Max daily loss", p.max_daily_loss_pct + "%"],
      ["Max drawdown (kill switch)", p.max_drawdown_pct + "%"],
      ["Leverage limit", p.leverage_limit + "x"],
      ["Max orders per minute", p.max_orders_per_minute]
    ];
    $("policy-kv").innerHTML = rows.map((r) => '<div class="k">' + esc(r[0]) + '</div><div class="v">' + esc(r[1]) + "</div>").join("");
  }

  function renderKill(st) {
    const active = !!st.active;
    const pill = $("kill-pill");
    pill.textContent = "Kill switch: " + (active ? "ON" : "off");
    pill.className = "pill dot " + (active ? "bad" : "ok");
    const rows = [
      ["State", active ? "ACTIVE — all new orders blocked" : "Inactive"],
      ["Scope", st.scope || "—"], ["Target", st.target || "—"],
      ["Triggered by", st.triggered_by || "—"], ["Reason", st.reason || "—"], ["Since", st.triggered_at || "—"]
    ];
    $("kill-kv").innerHTML = rows.map((r) => '<div class="k">' + esc(r[0]) + '</div><div class="v">' + esc(r[1]) + "</div>").join("");
  }
  async function loadKill() { renderKill(await api("/api/v1/killswitch")); }

  async function loadAudit() {
    const a = await api("/api/v1/audit?limit=60");
    $("audit-hint").innerHTML = "Tamper-evident log. Chain " + (a.chain_ok ? '<span class="pill ok">intact</span>' : '<span class="pill bad">BROKEN</span>') +
      " · Merkle root: " + esc(String(a.merkle_root || "").slice(0, 16)) + "…";
    const entries = (a.entries || []).slice().reverse();
    $("audit-body").innerHTML = entries.map((e) => {
      let details = JSON.stringify(e.payload || e.data || {});
      if (details.length > 110) details = details.slice(0, 110) + "…";
      return "<tr><td>" + esc(e.sequence) + '</td><td class="mono">' + esc(String(e.ts || "").replace("T", " ").slice(0, 19)) +
        "</td><td>" + esc(e.event_type) + "</td><td>" + esc(e.actor || "") +
        '</td><td class="mono">' + esc(details) + "</td></tr>";
    }).join("") || '<tr><td colspan="5" class="muted">No entries yet.</td></tr>';
  }

  function niceName(n) { const label = n.replace(/_/g, " "); return label.charAt(0).toUpperCase() + label.slice(1); }
  async function loadStrategies() {
    const names = await api("/api/v1/strategies");
    const options = names.map((n) => '<option value="' + esc(n) + '">' + esc(niceName(n)) + "</option>").join("");
    ["bt-strategy", "paper-strategy", "scan-strategy"].forEach((id) => {
      $(id).innerHTML = options;
      if (names.indexOf("regime_trend") >= 0) $(id).value = "regime_trend";
      else if (names.indexOf("vol_trend") >= 0) $(id).value = "vol_trend";
    });
  }
  function fillSymbols() {
    const opts = SYMBOLS.map((s) => '<option value="' + esc(s) + '">' + esc(s) + "</option>").join("");
    $("bt-symbol").innerHTML = opts; $("paper-symbol").innerHTML = opts; $("book-symbol").innerHTML = opts;
  }

  async function refreshAll() {
    await Promise.all([loadPolicy(), loadKill(), loadAudit(), window.BZ2.loadConnections(), window.BZ2.loadAiStatus()]);
  }

  // ---------- backtest ----------
  function renderResult(r) {
    const m = r.metrics || {};
    $("bt-title").textContent = "Results · " + String(r.strategy || "").replace(/_/g, " ");
    const pill = $("bt-source-pill");
    if (r.simulated) { pill.className = "pill warn"; pill.textContent = "Simulated data"; }
    else { pill.className = "pill ok"; pill.textContent = "Real market data · " + r.venue; }
    const sub = [];
    if (r.symbol) sub.push(r.symbol);
    if (r.interval) sub.push(r.interval);
    if (r.bars) sub.push(r.bars + " bars");
    if (r.data_hash) sub.push("data hash " + String(r.data_hash).slice(0, 12));
    $("bt-sub").textContent = sub.join(" · ");
    const ret = Number(m.total_return);
    const tiles = [
      ["Total return", pct(ret), ret >= 0 ? "pos" : "neg"],
      ["Sharpe", fmt(Number(m.sharpe), 2), ""],
      ["Max drawdown", pct(Number(m.max_drawdown)), ""],
      ["Trades", fmt(m.total_trades, 0), ""],
      ["Win rate", pct(Number(m.win_rate)), ""],
      ["Ending equity", money(Number(m.ending_equity)), ""]
    ];
    $("metric-grid").innerHTML = tiles.map((t) => '<div class="metric"><div class="k">' + esc(t[0]) + '</div><div class="v ' + t[2] + '">' + esc(t[1]) + "</div></div>").join("");
    curves.bt = r.equity_curve || [];
    lastResult = r;
    $("bt-csv").disabled = !r.report_csv;
    drawCurve("equity-chart", curves.bt);
    const notes = [r.note || ""];
    if (r.rejected_count) notes.push(r.rejected_count + " order attempt(s) were rejected by risk or cost rules.");
    if (r.warnings && r.warnings.length) notes.push("Warnings: " + r.warnings.join("; "));
    $("bt-note").textContent = notes.filter(Boolean).join(" ");
  }

  $("bt-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("bt-run"); btn.disabled = true;
    $("bt-status").innerHTML = '<span class="spinner"></span>Running backtest… this can take a few seconds with real data.';
    try {
      const body = {
        strategy: $("bt-strategy").value, source: $("bt-source").value, venue: $("bt-venue").value,
        symbol: $("bt-symbol").value, interval: $("bt-interval").value,
        bars: Math.max(300, Math.min(5000, parseInt($("bt-bars").value, 10) || 1500))
      };
      const res = await api("/api/v1/backtests", { method: "POST", body: body });
      renderResult(res); $("bt-status").textContent = ""; toast("Backtest finished.");
    } catch (e) { $("bt-status").textContent = "Backtest failed: " + e.message; toast("Backtest failed: " + e.message, true); }
    finally { btn.disabled = false; }
  });

  $("bt-csv").addEventListener("click", () => {
    if (!lastResult || !lastResult.report_csv) { toast("Run a backtest first.", true); return; }
    const name = ["breezy-report", lastResult.strategy, String(lastResult.symbol || "").replace("/", ""),
      lastResult.interval, String(lastResult.source || "")].join("-").replace(/[^a-zA-Z0-9._-]/g, "-");
    const blob = new Blob([lastResult.report_csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = name + ".csv"; document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast("Report CSV downloaded.");
  });

  // Shared helpers for the second script part.
  window.BZ = {
    $, esc, toast, api, fmt, pct, money, price, drawCurve, bindHover, curves,
    showTab, renderKill, loadAudit, refreshAll, loadStrategies, fillSymbols,
    showReset, clearSession, PAGE_TITLES, SYMBOLS,
    get token() { return token; }, setToken(v) { token = v; storeToken(v); },
    get me() { return me; }, setMe(v) { me = v; },
    get lastResult() { return lastResult; }, setLastResult(v) { lastResult = v; },
  };
  const s2 = document.createElement("script");
  s2.src = "/assets/dashboard2.js";
  document.body.appendChild(s2);
})();
