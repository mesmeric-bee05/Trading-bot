(function () {
  const BZ = window.BZ;
  const { $, esc, toast, api, fmt, pct, money, price, drawCurve, bindHover, curves,
    loadAudit, renderKill, showTab, refreshAll, loadStrategies, fillSymbols,
    showReset, clearSession } = BZ;
  let bookTimer = null;
  // Called from the first script part (login and logout handlers).
  window.enterApp = function () { return enterApp(); };
  window.stopBookAuto = function () { return stopBookAuto(); };
  window.BZ2 = {
    stopBookAuto: function () { stopBookAuto(); },
    ensureBook: function () { if (!bookLoaded) loadOrderBook(false); },
    loadOrderBook: function (s) { return loadOrderBook(s); },
    loadConnections: function () { return loadConnections(); },
    loadAiStatus: function () { return loadAiStatus(); },
  };
  // ---------- paper trading ----------
  $("paper-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("paper-run"); btn.disabled = true;
    $("paper-status").innerHTML = '<span class="spinner"></span>Running paper trading… orders go through the risk engine, order manager and simulated venue.';
    try {
      const body = {
        strategy: $("paper-strategy").value, source: $("paper-source").value, venue: $("paper-venue").value,
        symbol: $("paper-symbol").value, interval: $("paper-interval").value,
        bars: Math.max(300, Math.min(5000, parseInt($("paper-bars").value, 10) || 1500)),
        starting_cash: Math.max(100, Math.min(10000000, Number($("paper-cash").value) || 10000)),
        use_order_book: $("paper-book").checked
      };
      const r = await api("/api/v1/paper/run", { method: "POST", body: body });
      renderPaper(r); $("paper-status").textContent = ""; toast("Paper trading finished.");
    } catch (e) { $("paper-status").textContent = "Paper trading failed: " + e.message; toast("Paper trading failed: " + e.message, true); }
    finally { btn.disabled = false; }
  });

  function renderPaper(r) {
    $("paper-sub").textContent = [r.strategy.replace(/_/g, " "), r.symbol, r.interval, r.bars + " bars",
      r.source === "live" ? "real public data (" + r.venue + ")" : "simulated data",
      "starting cash " + money(r.starting_cash)].join(" · ");
    const ret = Number(r.total_return);
    const tiles = [
      ["Ending equity", money(r.ending_equity), ret >= 0 ? "pos" : "neg"],
      ["Total return", pct(ret), ret >= 0 ? "pos" : "neg"],
      ["Realised P&L", money(r.realized_pnl), Number(r.realized_pnl) >= 0 ? "pos" : "neg"],
      ["Fees paid", money(r.fees_paid), ""],
      ["Fills", fmt(r.fills_count, 0), ""],
      ["Risk rejections", fmt(r.rejected_count, 0), ""]
    ];
    $("paper-metrics").innerHTML = tiles.map((t) => '<div class="metric"><div class="k">' + esc(t[0]) + '</div><div class="v ' + t[2] + '">' + esc(t[1]) + "</div></div>").join("");
    curves.paper = r.equity_curve || [];
    drawCurve("paper-chart", curves.paper);
    const recon = $("paper-recon-pill");
    if (r.reconciliation) { recon.textContent = r.reconciliation.ok ? "Reconciliation OK" : "Reconciliation drift"; recon.className = "pill " + (r.reconciliation.ok ? "ok" : "bad"); }
    else { recon.textContent = "No reconciliation"; recon.className = "pill"; }
    const aud = $("paper-audit-pill");
    aud.textContent = r.audit_chain_ok ? "Audit chain intact" : "Audit chain BROKEN";
    aud.className = "pill " + (r.audit_chain_ok ? "ok" : "bad");
    $("paper-note").textContent = r.note || "";
    const reasons = r.rejected_reasons || [];
    $("paper-reject-body").innerHTML = reasons.map((x) => "<tr><td>" + esc(x.reason) + '</td><td class="num">' + esc(x.count) + "</td></tr>").join("") ||
      '<tr><td colspan="2" class="muted">No order was rejected by the risk engine.</td></tr>';
    const pos = r.positions || {}; const keys = Object.keys(pos);
    $("paper-positions").innerHTML = keys.map((k) => '<div class="k">' + esc(k) + '</div><div class="v">' + esc(fmt(pos[k], 6)) + "</div>").join("") ||
      '<div class="k">Cash only</div><div class="v">' + esc(money(r.ending_equity)) + "</div>";
    const fills = r.fills || [];
    $("paper-fills-body").innerHTML = fills.slice().reverse().map((f) =>
      '<tr><td class="mono">' + esc(String(f.ts).replace("T", " ").slice(0, 19)) + "</td><td>" + esc(f.symbol) +
      "</td><td>" + esc(f.side) + '</td><td class="num">' + esc(fmt(f.qty, 6)) + '</td><td class="num">' + esc(fmt(f.price, 2)) +
      '</td><td class="num">' + esc(fmt(f.fee, 4)) + "</td><td>" + esc(f.liquidity) + "</td></tr>").join("") ||
      '<tr><td colspan="7" class="muted">No fills. The strategy found no valid entry, or the risk engine blocked every order.</td></tr>';
    $("paper-fills-hint").textContent = fills.length >= 200
      ? "Showing the most recent 200 of " + r.fills_count + " fills."
      : "Fills show every simulated execution (" + r.fills_count + " total).";
  }

  // ---------- all 10 markets ----------
  $("scan-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("scan-run"); btn.disabled = true;
    $("scan-status").innerHTML = '<span class="spinner"></span>Running backtest and promotion gate for 10 markets… up to a minute.';
    $("scan-summary").textContent = "Scan in progress…";
    try {
      const res = await api("/api/v1/markets/scan", { method: "POST", body: {
        strategy: $("scan-strategy").value, venue: $("scan-venue").value,
        interval: $("scan-interval").value,
        bars: Math.max(1000, Math.min(5000, parseInt($("scan-bars").value, 10) || 2500))
      }});
      renderScan(res); $("scan-status").textContent = ""; toast("10-market scan finished.");
    } catch (e) {
      $("scan-status").textContent = "Scan failed: " + e.message;
      $("scan-summary").textContent = "Run the test to see each market's backtest and gate verdict.";
      toast("Scan failed: " + e.message, true);
    } finally { btn.disabled = false; }
  });

  function renderScan(res) {
    const s = res.summary || {};
    $("scan-summary").textContent = "Strategy: " + res.strategy.replace(/_/g, " ") + " · " + res.venue + " " +
      res.interval + " · " + res.bars + " bars · walk-forward " + res.train_bars + "/" + res.test_bars +
      "/" + res.purge_bars + " · completed " + s.completed + " of " + s.markets + " · gate passed " + s.gate_passed +
      " · gate rejected " + s.gate_rejected + (s.errors ? " · errors " + s.errors : "") + " · " + res.took_seconds + " s";
    const rows = res.results || [];
    $("scan-body").innerHTML = rows.map((r) => {
      if (!r.ok) return "<tr><td><strong>" + esc(r.symbol) + '</strong></td><td colspan="11" class="muted">' + esc(r.error || "failed") + "</td></tr>";
      const retCls = Number(r.full_return) >= 0 ? "pos" : "neg";
      const verdictClass = r.gate_passed ? "ok" : "bad";
      const verdict = r.gate_passed ? "PROMOTE" : "REJECT";
      const details = r.gate_passed ? "All checks passed" : (r.failed_checks || []).join(", ");
      const dd = (r.full_max_drawdown === null || r.full_max_drawdown === undefined) ? "—" : (Number(r.full_max_drawdown) * 100).toFixed(2) + "%";
      return "<tr><td><strong>" + esc(r.symbol) + '</strong><div class="muted" style="font-size:11px;">' + esc(r.bars) + " bars · " + esc(r.origin || "") + "</div></td>" +
        '<td class="num">' + esc(r.bars) + "</td>" +
        '<td class="num" style="color:' + (retCls === "pos" ? "#4ade80" : "#fca5a5") + '">' + esc(pct(r.full_return)) + "</td>" +
        '<td class="num">' + esc(fmt(r.full_sharpe, 2)) + '</td><td class="num">' + esc(dd) + "</td>" +
        '<td class="num">' + esc(r.full_trades) + '</td><td class="num">' + esc(r.rejected_count) + "</td>" +
        '<td class="num">' + esc(r.gate_score) + '</td><td><span class="pill ' + verdictClass + '">' + verdict + "</span></td>" +
        '<td class="num">' + esc(pct(r.oos_return)) + '</td><td class="num">' + esc(fmt(r.dsr, 3)) + "</td>" +
        '<td class="muted">' + esc(details) + "</td></tr>";
    }).join("") || '<tr><td colspan="12" class="muted">No results.</td></tr>';
    $("scan-note").textContent = res.note || "";
  }

  // ---------- order book ----------
  let bookLoaded = false;
  function stopBookAuto() {
    if (bookTimer) { clearInterval(bookTimer); bookTimer = null; }
    const b = $("book-auto");
    if (b) { b.textContent = "Auto refresh: off"; b.setAttribute("aria-pressed", "false"); }
  }
  function toggleBookAuto() {
    const b = $("book-auto");
    if (bookTimer) { stopBookAuto(); return; }
    b.textContent = "Auto refresh: on (3 s)"; b.setAttribute("aria-pressed", "true");
    bookTimer = setInterval(() => {
      if (!document.hidden && !$("app-view").classList.contains("hidden")) loadOrderBook(true);
    }, 3000);
  }
  async function loadOrderBook(silent) {
    const venue = $("book-venue").value, symbol = $("book-symbol").value, depth = $("book-depth").value;
    const pill = $("book-pill");
    if (!silent) {
      pill.className = "pill warn"; pill.textContent = "Loading…";
      $("book-status").innerHTML = '<span class="spinner"></span>Fetching the public order book from ' + esc(venue.toUpperCase()) + "…";
    }
    try {
      const b = await api("/api/v1/market/orderbook?venue=" + encodeURIComponent(venue) + "&symbol=" + encodeURIComponent(symbol) + "&limit=" + encodeURIComponent(depth));
      renderBook(b); bookLoaded = true;
      $("book-status").textContent = "";
    } catch (e) {
      pill.className = "pill bad"; pill.textContent = "Failed";
      $("book-status").textContent = "Order book failed: " + e.message;
      if (!silent) toast("Order book failed: " + e.message, true);
      stopBookAuto();
    }
  }
  function renderBook(b) {
    const pill = $("book-pill");
    pill.className = "pill ok"; pill.textContent = b.venue.toUpperCase() + " · " + b.symbol + " · live";
    $("book-bid").textContent = price(b.best_bid);
    $("book-ask").textContent = price(b.best_ask);
    $("book-mid").textContent = price(b.mid);
    $("book-spread").textContent = price(b.spread) + (b.spread_pct != null ? " (" + Number(b.spread_pct).toFixed(4) + "%)" : "");
    const bids = b.bids || [], asks = b.asks || [];
    let cumB = 0; const bidRows = bids.map(([p, q]) => { cumB += q; return { p, q, total: cumB }; });
    const maxB = cumB || 1;
    let cumA = 0; const askRows = asks.map(([p, q]) => { cumA += q; return { p, q, total: cumA }; });
    const maxA = cumA || 1;
    $("book-bids").innerHTML = bidRows.map((r) =>
      '<tr><td class="price bar"><span class="depth" style="width:' + ((r.total / maxB) * 100).toFixed(1) + '%"></span><span class="cell">' + esc(price(r.p)) + "</span></td>" +
      '<td class="num bar"><span class="depth" style="width:' + ((r.total / maxB) * 100).toFixed(1) + '%"></span><span class="cell">' + esc(fmt(r.q, 5)) + "</span></td>" +
      '<td class="num">' + esc(fmt(r.total, 5)) + "</td></tr>").join("");
    $("book-asks").innerHTML = askRows.map((r) =>
      '<tr><td class="price bar"><span class="depth" style="width:' + ((r.total / maxA) * 100).toFixed(1) + '%"></span><span class="cell">' + esc(price(r.p)) + "</span></td>" +
      '<td class="num bar"><span class="depth" style="width:' + ((r.total / maxA) * 100).toFixed(1) + '%"></span><span class="cell">' + esc(fmt(r.q, 5)) + "</span></td>" +
      '<td class="num">' + esc(fmt(r.total, 5)) + "</td></tr>").join("");
    const ts = b.timestamp ? new Date(b.timestamp).toLocaleTimeString() : new Date().toLocaleTimeString();
    const totBid = bids.reduce((a, x) => a + x[1], 0), totAsk = asks.reduce((a, x) => a + x[1], 0);
    const ratio = totAsk > 0 ? (totBid / totAsk) : null;
    $("book-note").textContent = (b.note || "") + " Updated " + ts + ". Top " + bids.length + " levels: bid size " + fmt(totBid, 4) +
      " vs ask size " + fmt(totAsk, 4) + (ratio ? " (bid/ask " + ratio.toFixed(2) + ")" : "") + ".";
  }
  $("book-load").addEventListener("click", () => loadOrderBook(false));
  $("book-auto").addEventListener("click", toggleBookAuto);
  ["book-venue", "book-symbol", "book-depth"].forEach((id) => $(id).addEventListener("change", () => { bookLoaded = false; loadOrderBook(false); }));

  // ---------- broker keys ----------
  async function loadConnections() {
    const list = await api("/api/v1/connections");
    if (!list.length) {
      $("conn-body").innerHTML = '<tr><td colspan="6" class="muted">No keys saved yet. Add your OKX demo keys above.</td></tr>';
      return;
    }
    $("conn-body").innerHTML = list.map((c) =>
      "<tr><td><strong>" + esc(c.venue) + "</strong>" + (c.sandbox ? '<div class="muted" style="font-size:11px;">demo / testnet</div>' : "") + "</td>" +
      "<td>" + esc(c.label || "—") + '</td><td class="mono">' + esc(c.api_key) + "</td>" +
      "<td>" + esc((c.permissions || []).join(", ")) + "</td>" +
      "<td>" + (c.has_passphrase ? "passphrase saved" : "no passphrase") + "</td>" +
      '<td><div style="display:flex; gap:6px; flex-wrap:wrap;">' +
      '<button type="button" data-conn-act="verify" data-id="' + esc(c.connection_id) + '">Verify on demo</button>' +
      '<button type="button" class="danger" data-conn-act="delete" data-id="' + esc(c.connection_id) + '">Delete</button>' +
      "</div></td></tr>").join("");
  }

  $("conn-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("conn-save"); btn.disabled = true; $("conn-status").textContent = "";
    try {
      await api("/api/v1/connections", { method: "POST", body: {
        venue: $("conn-venue").value, label: $("conn-label").value.trim(),
        api_key: $("conn-key").value.trim(), api_secret: $("conn-secret").value.trim(),
        passphrase: $("conn-passphrase").value.trim() || null, permissions: ["read", "trade"], sandbox: true
      }});
      $("conn-key").value = ""; $("conn-secret").value = ""; $("conn-passphrase").value = ""; $("conn-label").value = "";
      await loadConnections();
      $("conn-status").textContent = "Key saved encrypted on the server. Press “Verify on demo” to test the order cycle.";
      toast("Key saved securely."); loadAudit().catch(() => {});
    } catch (e) { $("conn-status").textContent = "Could not save the key: " + e.message; toast("Could not save the key: " + e.message, true); }
    finally { btn.disabled = false; }
  });

  $("conn-body").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-conn-act]");
    if (!btn) return;
    const id = btn.getAttribute("data-id"), act = btn.getAttribute("data-conn-act");
    if (act === "delete") {
      if (!confirm("Delete this saved key? The encrypted key will be removed from this session.")) return;
      try {
        await api("/api/v1/connections/" + encodeURIComponent(id), { method: "DELETE" });
        $("verify-result").innerHTML = ""; await loadConnections(); toast("Key deleted.");
      } catch (e) { toast(e.message, true); }
      return;
    }
    if (act === "verify") {
      btn.disabled = true; const old = btn.textContent; btn.textContent = "Checking…";
      $("verify-result").innerHTML = '<p class="hint"><span class="spinner"></span>Running the adapter check on the demo venue. It places one small post-only limit order, queries it and cancels it.</p>';
      try {
        const rep = await api("/api/v1/connections/" + encodeURIComponent(id) + "/verify", { method: "POST", body: { symbol: "BTC/USDT" } });
        const rows = (rep.checks || []).map((c) => "<tr><td>" + (c.passed ? '<span class="pill ok">PASS</span>' : '<span class="pill bad">FAIL</span>') +
          "</td><td>" + esc(c.name) + '</td><td class="mono">' + esc(c.detail || "") + "</td></tr>").join("");
        $("verify-result").innerHTML = '<p class="hint"><strong>Adapter check ' + (rep.ok ? "passed" : "failed") + " · " + esc(rep.venue) + " demo/testnet</strong> " +
          (rep.order_cycle_tested ? "Order submit, query and cancel were tested." : "Order cycle was not tested (no keys used).") + "</p>" +
          '<div class="table-scroll"><table><thead><tr><th>Result</th><th>Check</th><th>Detail</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
        toast(rep.ok ? "Adapter verification passed." : "Adapter verification failed. See the checks.", !rep.ok);
        loadAudit().catch(() => {});
      } catch (e) {
        $("verify-result").innerHTML = '<p class="hint" style="color:#fca5a5;">Verification failed: ' + esc(e.message) + "</p>";
        toast("Verification failed: " + e.message, true);
      } finally { btn.disabled = false; btn.textContent = old; }
    }
  });

  // ---------- AI assistant ----------
  const providerNames = { openrouter: "OpenRouter", byteplus: "BytePlus ModelArk", "openai-compatible": "OpenAI-compatible", builtin: "built-in" };
  async function loadAiStatus() {
    const s = await api("/api/v1/assistant/status");
    const configured = !!s.configured;
    document.querySelectorAll("[data-ai-status]").forEach((el) => {
      el.textContent = configured ? "Hosted AI configured: " + (providerNames[s.provider] || s.provider) + " · " + s.model
        : "Built-in answers (no hosted model key on the server)";
      el.className = "pill " + (configured ? "warn" : "");
    });
    $("ai-detail").textContent = configured
      ? "Provider: " + (providerNames[s.provider] || s.provider) + " · Model: " + s.model + " · Endpoint: " + s.base_url +
        " · Mode: hosted if the model is activated, otherwise built-in fallback."
      : "No hosted model key is set. The assistant still answers with built-in explanations.";
  }
  async function testAi() {
    const buttons = document.querySelectorAll("[data-ai-test-btn]");
    buttons.forEach((b) => { b.disabled = true; });
    $("ai-test-result").innerHTML = '<span class="spinner"></span>Testing the hosted model…';
    try {
      const r = await api("/api/v1/assistant/test", { method: "POST" });
      let summary;
      if (r.mode === "llm") summary = "Hosted model answered (" + (providerNames[r.provider] || r.provider) + " · " + r.model + ").";
      else if (r.mode === "builtin_fallback") summary = "Hosted model is not reachable, so the assistant uses built-in answers.\nProvider error: " + (r.error || "unknown");
      else summary = "No hosted model key is set; the assistant uses built-in answers.";
      $("ai-test-result").textContent = summary + "\n\nSample answer:\n" + (r.answer || "");
      toast(r.mode === "llm" ? "Hosted AI answered." : "Hosted AI check finished.", r.mode !== "llm");
      loadAudit().catch(() => {});
    } catch (e) { $("ai-test-result").textContent = "Test failed: " + e.message; toast("AI test failed: " + e.message, true); }
    finally { buttons.forEach((b) => { b.disabled = false; }); }
  }
  document.querySelectorAll("[data-ai-test-btn]").forEach((btn) => btn.addEventListener("click", testAi));

  function assistantContext() {
    if (!BZ.lastResult) return {};
    return { strategy: BZ.lastResult.strategy, params: BZ.lastResult.params, symbol: BZ.lastResult.symbol,
      interval: BZ.lastResult.interval, bars: BZ.lastResult.bars, source: BZ.lastResult.source,
      venue: BZ.lastResult.venue, start: BZ.lastResult.start, end: BZ.lastResult.end,
      data_hash: BZ.lastResult.data_hash, metrics: BZ.lastResult.metrics,
      rejected_count: BZ.lastResult.rejected_count, warnings: BZ.lastResult.warnings, note: BZ.lastResult.note };
  }
  async function askAssistant() {
    const q = ($("asst-q").value || "").trim();
    if (q.length < 2) { toast("Type a question first.", true); return; }
    const btn = $("asst-ask"); btn.disabled = true;
    $("asst-status").innerHTML = '<span class="spinner"></span>Thinking…'; $("asst-answer").textContent = "";
    try {
      const res = await api("/api/v1/assistant", { method: "POST", body: { question: q, context: assistantContext() } });
      const modeLabel = res.mode === "llm" ? "Hosted model" : (res.mode === "builtin_fallback" ? "Built-in answer (model unreachable)" : "Built-in answer");
      $("asst-status").textContent = modeLabel + " · " + (res.disclaimer || "") + (res.error ? " · Provider error: " + res.error : "");
      $("asst-answer").textContent = res.answer || "";
    } catch (e) { $("asst-status").textContent = "Assistant failed: " + e.message; toast("Assistant failed: " + e.message, true); }
    finally { btn.disabled = false; }
  }
  $("asst-ask").addEventListener("click", askAssistant);
  $("asst-q").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); askAssistant(); } });

  // ---------- kill switch ----------
  $("kill-trigger").addEventListener("click", async () => {
    const reason = ($("kill-reason").value || "").trim();
    if (reason.length < 3) { toast("Write a reason (at least 3 characters).", true); return; }
    try {
      const st = await api("/api/v1/killswitch/trigger", { method: "POST", body: { reason: reason, scope: "GLOBAL" } });
      renderKill(st); $("kill-reason").value = ""; toast("Kill switch is ON. New orders are blocked."); loadAudit();
    } catch (e) { toast(e.message, true); }
  });
  $("kill-reset").addEventListener("click", async () => {
    try {
      const st = await api("/api/v1/killswitch/reset", { method: "POST", body: { reason: ($("kill-reason").value || "").trim() } });
      renderKill(st); $("kill-reason").value = ""; toast("Kill switch is off."); loadAudit();
    } catch (e) { toast(e.message, true); }
  });

  // ---------- account ----------
  function renderMe() {
    const me = BZ.me;
    const initial = (me.username || "?").trim().charAt(0).toUpperCase();
    $("avatar").textContent = initial;
    $("side-name").textContent = me.username;
    $("side-role").textContent = me.role;
    $("who-user").textContent = me.username + " · " + me.tenant_id;
    const rows = [["Name", me.username], ["Email", me.email || "—"], ["Role", me.role],
      ["Workspace", me.tenant_id], ["Storage", "Encrypted server store"]];
    $("account-kv").innerHTML = rows.map((r) => '<div class="k">' + esc(r[0]) + '</div><div class="v">' + esc(r[1]) + "</div>").join("");
  }
  $("pw-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = $("pw-msg"); msg.className = "msg"; msg.textContent = "";
    const cur = $("pw-current").value, n1 = $("pw-new").value, n2 = $("pw-new2").value;
    if (n1 !== n2) { msg.textContent = "The two new passwords do not match."; return; }
    const btn = $("pw-btn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Updating…';
    try {
      const r = await api("/api/v1/me/password", { method: "POST", body: { current_password: cur, new_password: n1 } });
      if (r.access_token) { BZ.setToken(r.access_token); }
      $("pw-form").reset();
      msg.className = "msg ok"; msg.textContent = "Password updated. Use the new password next time you sign in.";
      toast("Password updated.");
      loadAudit().catch(() => {});
    } catch (e) { msg.textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Update password"; }
  });

  $("refresh-btn").addEventListener("click", async () => {
    try { await refreshAll(); toast("Refreshed."); } catch (e) { toast(e.message, true); }
  });

  async function enterApp() {
    BZ.setMe(await api("/api/v1/me"));
    renderMe();
    $("login-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");
    showTab("research");
    await loadStrategies();
    await refreshAll();
    drawCurve("equity-chart", []); drawCurve("paper-chart", []);
  }

  // ---------- start ----------
  fillSymbols();
  bindHover("equity-chart", () => BZ.curves.bt);
  bindHover("paper-chart", () => BZ.curves.paper);
  try {
    const reset = new URLSearchParams(location.search).get("reset");
    if (reset) { showReset(reset); return; }
    const saved = sessionStorage.getItem("breezy_token");
    if (saved) { BZ.setToken(saved); enterApp().catch(() => { clearSession("Your session ended. Sign in again."); }); }
  } catch (e) {}
})();
