/* Knovera mobile SPA. Hash routes. Stock writes only via /api/gate/scan/. */
(function () {
  const cfg = window.KNOVERA || {};
  const root = document.getElementById("app");
  const state = {
    boot: null,
    net: navigator.onLine ? "synced" : "offline",
    scan: { stream: null, raf: 0, pending: null, mode: "idle", error: "", busy: false },
    chart: null,
  };

  function csrf() {
    const m = document.cookie.match(/csrftoken=([^;]+)/);
    return (m && decodeURIComponent(m[1])) || cfg.csrf || "";
  }

  function go(path) {
    if (!path.startsWith("/")) path = "/" + path;
    location.hash = "#" + path;
  }

  function route() {
    const h = (location.hash || "#/").replace(/^#/, "");
    return h.startsWith("/") ? h : "/" + h;
  }

  function parts() {
    return route().split("/").filter(Boolean);
  }

  function setNet(s) {
    state.net = s;
    const el = document.getElementById("net");
    if (!el) return;
    el.className = "net " + s;
    el.hidden = s === "synced";
    el.textContent = ({
      offline: "WAITING FOR NETWORK",
      syncing: "SYNCING",
      waiting: "WAITING FOR NETWORK",
      failed: "FAILED",
      synced: "SYNCED",
    })[s] || s;
  }

  async function api(url, opts) {
    opts = opts || {};
    const headers = Object.assign({ "X-CSRFToken": csrf() }, opts.headers || {});
    if (opts.body && typeof opts.body !== "string") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    if (!navigator.onLine) {
      setNet("waiting");
      throw new Error("offline");
    }
    if (opts.method && opts.method !== "GET") setNet("syncing");
    const r = await fetch(url, Object.assign({ credentials: "same-origin" }, opts, { headers }));
    let data = {};
    try { data = await r.json(); } catch (e) { data = { ok: false, error: "Bad response" }; }
    if (r.status === 403) {
      setNet("synced");
      if (data.code === "2fa_setup") {
        location.href = cfg.setup2fa || "/security/2fa/setup/?next=/app/";
        throw new Error(data.detail || "2FA setup required");
      }
      throw new Error(data.detail || "No access");
    }
    if (!r.ok && data.ok === false) {
      setNet(opts.method && opts.method !== "GET" ? "failed" : "synced");
      return data;
    }
    setNet("synced");
    return data;
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function navOn(key) {
    document.querySelectorAll(".nav a, .nav .scan-fab").forEach((el) => {
      el.classList.toggle("on", el.dataset.tab === key);
    });
  }

  function topbar(extra) {
    const b = state.boot || {};
    const unread = b.unread || 0;
    const name = (b.user && b.user.name) || "";
    return `<header class="chrome">
      <div class="brandbar">
        <span class="brand">Knovera</span>
        <span class="spacer"></span>
        ${extra || ""}
        ${b.nav && b.nav.notifications ? `<button class="icon-btn" id="bell" aria-label="Notifications">
          <svg width="18" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
          ${unread ? `<span class="badge">${unread > 9 ? "9+" : unread}</span>` : ""}
        </button>` : ""}
        <button class="icon-btn" id="me" aria-label="Profile">${(name || "?").slice(0, 1)}</button>
      </div>
      <div class="greet"><div class="hi">${esc(b.greeting || "Knovera")} ${esc(name)}</div>
      <div class="dt">${esc(b.date || "")}</div></div>
    </header>`;
  }

  function bindTop() {
    const bell = document.getElementById("bell");
    if (bell) bell.onclick = () => go("/notifications");
    const me = document.getElementById("me");
    if (me) me.onclick = () => go("/more");
  }

  function maxBar(rows) {
    let m = 0;
    (rows || []).forEach((r) => { const n = Math.abs(parseFloat(r.qty) || 0); if (n > m) m = n; });
    return m || 1;
  }

  function factoryBlock(title, block) {
    if (!block) return "";
    const max = maxBar(block.rows);
    const rows = (block.rows || []).map((r) => {
      const pct = Math.round((Math.abs(parseFloat(r.qty) || 0) / max) * 100);
      const big = r.label.indexOf("Closing") >= 0 || r.label.indexOf("Opening") >= 0;
      return `<div class="row"><div class="lbl">${esc(r.label)}${r.trend ? ` <span class="trend ${r.trend}">${r.trend === "up" ? "▲" : r.trend === "down" ? "▼" : "–"}</span>` : ""}</div>
        <div class="val ${big ? "big" : ""}">${esc(r.qty)}</div></div>
        <div class="bar"><i style="width:${pct}%"></i></div>`;
    }).join("");
    return `<section class="card"><div class="sec" style="margin-top:0">${esc(title)}</div>${rows}</section>`;
  }

  async function renderHome() {
    navOn("home");
    const data = await api("/api/mobile/home/");
    const kpis = (data.kpis || []).map((k) => `<div class="kpi"><div class="lbl">${esc(k.label)}</div><div class="num">${esc(k.value)}</div></div>`).join("");
    const attn = (data.attention || []).map((a) => `<div class="card attn"><div class="txt">${esc(a.title)}</div>
      <button class="btn secondary" style="width:auto;min-height:40px;padding:0 14px" data-go="${esc(a.route)}">${esc(a.action)}</button></div>`).join("");
    const slips = (data.dispatches || []).map((d) => `<a class="list-item" href="#/dispatch/${d.id}">
      <div class="meta"><div class="title">${esc(d.slip_no)}</div><div class="sub">${esc(d.party)} · ${esc(d.vehicle)}</div></div>
      <div><div class="qty">${esc(d.quantity)}</div><span class="chip ${d.status.toLowerCase()}">${esc(d.status)}</span></div></a>`).join("");
    const scan = state.boot && state.boot.nav && state.boot.nav.scan;
    root.innerHTML = topbar() + `<main class="page">
      ${scan ? `<button class="btn scan-cta" id="goScan">SCAN DISPATCH</button>` : ""}
      ${kpis ? `<div class="sec">Business overview</div><div class="kpis">${kpis}</div>` : ""}
      ${data.factory ? `<div class="sec">Factory today</div>${factoryBlock("Raw material", data.factory.raw)}${factoryBlock("Finished goods", data.factory.finished)}` : ""}
      ${attn ? `<div class="sec">Needs attention</div>${attn}` : ""}
      ${slips ? `<div class="sec">Today's dispatches</div><div class="card">${slips}</div>` : ""}
    </main>`;
    bindTop();
    const goScan = document.getElementById("goScan");
    if (goScan) goScan.onclick = () => go("/scan");
    root.querySelectorAll("[data-go]").forEach((b) => { b.onclick = () => go(b.getAttribute("data-go")); });
  }

  function stopCamera() {
    const s = state.scan;
    if (s.raf) cancelAnimationFrame(s.raf);
    s.raf = 0;
    if (s.stream) s.stream.getTracks().forEach((t) => t.stop());
    s.stream = null;
  }

  function looksUuid(s) {
    return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(s);
  }

  function scanBody(raw) {
    const value = (raw || "").trim();
    if (!value) return null;
    return looksUuid(value) ? { qr_token: value } : { slip_no: value.toUpperCase() };
  }

  function renderScanChrome(inner) {
    navOn("scan");
    root.innerHTML = topbar() + `<main class="page">${inner}</main>`;
    bindTop();
  }

  function slipCard(d, extra) {
    const line = (d.lines && d.lines[0]) || {};
    const more = (d.lines && d.lines.length > 1) ? `<div class="muted">+${d.lines.length - 1} more line(s)</div>` : "";
    return `<div class="slip-no">${esc(d.slip_no)}</div>
      <div style="font-size:20px;font-weight:650;margin:6px 0">${esc(d.party)}</div>
      <div>${esc(line.product || "")}</div>${more}
      <div class="row"><div class="lbl">Quantity</div><div class="val big">${esc(line.units || "")} ${esc(line.unit || "")}</div></div>
      <div class="row"><div class="lbl">Vehicle</div><div class="val">${esc(d.vehicle || "—")}</div></div>
      <div class="row"><div class="lbl">Dispatch Date</div><div class="val">${esc(d.dispatch_date || "")}</div></div>
      ${extra || ""}`;
  }

  function impactHtml(d) {
    const rows = d.stock_impact || [];
    if (!rows.length) return "";
    return rows.map((r) => `<div class="sec">Stock impact · ${esc(r.product)}</div>
      <div class="card impact">
        <div class="col"><div class="muted">Before</div><b>${esc(r.before)}</b><div class="muted">${esc(r.unit)}</div></div>
        <div class="col"><div class="muted">Dispatch</div><b>−${esc(r.dispatch)}</b></div>
        <div class="col"><div class="muted">After</div><b>${esc(r.after)}</b></div>
      </div>`).join("");
  }

  async function lookupSlip(raw) {
    const body = scanBody(raw);
    if (!body || state.scan.busy) return;
    state.scan.busy = true;
    try {
      const d = await api("/api/gate/lookup/", { method: "POST", body: body });
      if (!d.ok) {
        state.scan.mode = "error";
        state.scan.error = d.error || "Unknown slip";
        state.scan.pending = null;
      } else if (d.gated || !d.can_dispatch) {
        state.scan.mode = "already";
        state.scan.pending = { body, slip: d };
      } else {
        state.scan.mode = "preview";
        state.scan.pending = { body, slip: d };
      }
      paintScan();
    } catch (e) {
      state.scan.mode = "error";
      state.scan.error = "Network error — retry";
      paintScan();
    }
    state.scan.busy = false;
  }

  async function confirmSlip() {
    const p = state.scan.pending;
    if (!p || !p.body) return;
    const btn = document.getElementById("confirmBtn");
    if (btn) btn.disabled = true;
    try {
      const d = await api("/api/gate/scan/", { method: "POST", body: p.body });
      if (!d.ok) {
        state.scan.mode = "error";
        state.scan.error = d.error || "Rejected";
        paintScan();
        return;
      }
      if (d.already_gated && !d.stock_reduced) {
        state.scan.mode = "already";
        state.scan.pending = { body: p.body, slip: d };
      } else if (d.stock_reduced) {
        state.scan.mode = "success";
        state.scan.pending = { body: p.body, slip: d };
      } else {
        state.scan.mode = "already";
        state.scan.pending = { body: p.body, slip: d };
      }
      paintScan();
    } catch (e) {
      setNet("failed");
      state.scan.mode = "error";
      state.scan.error = "Not confirmed — stock unchanged. Retry.";
      paintScan();
    }
  }

  function resetScan() {
    state.scan.mode = "idle";
    state.scan.pending = null;
    state.scan.error = "";
    paintScan();
    startCamera();
  }

  function paintScan() {
    if (state.scan.mode !== "idle") stopCamera();
    const mode = state.scan.mode;
    const p = state.scan.pending;
    let body = "";
    if (mode === "idle") {
      body = `<div class="video-wrap"><video id="scanVideo" playsinline autoplay muted></video><div class="scan-frame"></div></div>
        <p class="muted" style="text-align:center;margin:10px 0">Point camera at the dispatch slip QR</p>
        <input class="search-box" id="slipIn" placeholder="Or type slip no (DS…)">
        <button class="btn secondary" id="fetchBtn" style="margin-top:8px">Fetch slip</button>`;
    } else if (mode === "preview" && p) {
      body = `<div class="card">${slipCard(p.slip)}${impactHtml(p.slip)}</div>
        <button class="btn scan-cta" id="confirmBtn">CONFIRM DISPATCH</button>
        <button class="btn secondary" id="nextBtn">Cancel</button>`;
    } else if (mode === "already" && p) {
      const d = p.slip;
      body = `<div class="err-banner">ALREADY PROCESSED</div>
        <div class="card">${slipCard(d)}
          <div class="row"><div class="lbl">Processed at</div><div class="val">${esc((d.gated_at || "").replace("T", " ").slice(0, 16))}</div></div>
          <div class="row"><div class="lbl">Processed by</div><div class="val">${esc(d.gated_by || "—")}</div></div>
          <div class="row"><div class="lbl">Status</div><div class="val">${esc(d.status_display)}</div></div>
        </div>
        <button class="btn scan-cta" id="nextBtn">SCAN NEXT</button>`;
    } else if (mode === "success" && p) {
      body = `<div class="ok-banner">STOCK UPDATED</div>
        <div class="card">${slipCard(p.slip)}${impactHtml(p.slip)}</div>
        <button class="btn scan-cta" id="nextBtn">SCAN NEXT</button>`;
    } else {
      body = `<div class="err-banner">${esc(state.scan.error || "Error")}</div>
        <button class="btn" id="nextBtn">Try again</button>`;
    }
    renderScanChrome(body);
    const fetchBtn = document.getElementById("fetchBtn");
    const slipIn = document.getElementById("slipIn");
    if (fetchBtn && slipIn) {
      fetchBtn.onclick = () => lookupSlip(slipIn.value);
      slipIn.addEventListener("keydown", (e) => { if (e.key === "Enter") lookupSlip(slipIn.value); });
    }
    const confirmBtn = document.getElementById("confirmBtn");
    if (confirmBtn) confirmBtn.onclick = confirmSlip;
    const nextBtn = document.getElementById("nextBtn");
    if (nextBtn) nextBtn.onclick = resetScan;
  }

  async function startCamera() {
    const video = document.getElementById("scanVideo");
    if (!video) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
      state.scan.stream = stream;
      video.srcObject = stream;
      await video.play();
    } catch (e) {
      return;
    }
    let detector = null;
    if ("BarcodeDetector" in window) {
      try { detector = new BarcodeDetector({ formats: ["qr_code"] }); } catch (e) { detector = null; }
    }
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    const tick = async () => {
      if (state.scan.mode !== "idle" || !document.getElementById("scanVideo")) return;
      try {
        if (detector) {
          const codes = await detector.detect(video);
          if (codes.length) { lookupSlip(codes[0].rawValue); return; }
        } else if (window.jsQR && video.videoWidth) {
          canvas.width = video.videoWidth;
          canvas.height = video.videoHeight;
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
          const code = window.jsQR(img.data, img.width, img.height);
          if (code && code.data) { lookupSlip(code.data); return; }
        }
      } catch (e) {}
      state.scan.raf = requestAnimationFrame(tick);
    };
    state.scan.raf = requestAnimationFrame(tick);
  }

  async function renderScan() {
    stopCamera();
    state.scan.mode = "idle";
    state.scan.pending = null;
    paintScan();
    startCamera();
  }

  async function renderStock(id) {
    navOn("more");
    if (id) {
      const d = await api("/api/mobile/stock/" + id + "/");
      if (!d.ok) { root.innerHTML = topbar() + `<main class="page"><div class="err-banner">${esc(d.error)}</div></main>`; bindTop(); return; }
      const t = d.today || {};
      root.innerHTML = topbar() + `<main class="page">
        <div class="slip-no">${esc(d.name)}</div>
        <div class="muted">${esc(d.code)}</div>
        <div class="card">
          <div class="row"><div class="lbl">Current stock</div><div class="val big">${esc(d.qty)} ${esc(d.unit)}</div></div>
          <div class="row"><div class="lbl">Status</div><div class="val"><span class="chip ${d.status === "Healthy" ? "healthy" : "low"}">${esc(d.status)}</span></div></div>
        </div>
        <div class="sec">Today</div>
        <div class="card">
          <div class="row"><div class="lbl">Received</div><div class="val">${esc(t.received)}</div></div>
          <div class="row"><div class="lbl">Consumed</div><div class="val">${esc(t.consumed)}</div></div>
          <div class="row"><div class="lbl">Produced</div><div class="val">${esc(t.produced)}</div></div>
          <div class="row"><div class="lbl">Dispatched</div><div class="val">${esc(t.dispatched)}</div></div>
          <div class="row"><div class="lbl">Returned</div><div class="val">${esc(t.returned)}</div></div>
          <div class="row"><div class="lbl">Wastage</div><div class="val">${esc(t.wastage)}</div></div>
        </div>
        <div class="sec">Recent movement</div>
        <div class="card">${(d.recent || []).map((r) => `<div class="row"><div class="lbl">${esc(r.at)} · ${esc(r.reason)}</div><div class="val">${esc(r.qty)}</div></div>`).join("") || "<div class='empty'>No movement</div>"}</div>
      </main>`;
      bindTop();
      return;
    }
    const d = await api("/api/mobile/stock/");
    function block(title, rows) {
      return `<div class="sec">${esc(title)}</div><div class="card">${(rows || []).map((r) => `<a class="list-item" href="#/stock/${r.id}">
        <div class="meta"><div class="title">${esc(r.name)}</div><div class="sub">${esc(r.qty)} ${esc(r.unit)} · ${esc(r.value)}</div></div>
        <span class="chip ${r.status === "Healthy" ? "healthy" : "low"}">${esc(r.status)}</span></a>`).join("") || "<div class='empty'>None</div>"}</div>`;
    }
    root.innerHTML = topbar() + `<main class="page">${block("Raw material stock", d.raw)}${block("Finished goods stock", d.finished)}</main>`;
    bindTop();
  }

  async function renderDispatches() {
    navOn("home");
    const d = await api("/api/mobile/dispatches/");
    const scan = state.boot && state.boot.nav && state.boot.nav.scan;
    root.innerHTML = topbar() + `<main class="page">
      ${scan ? `<button class="btn scan-cta" id="goScan">SCAN DISPATCH</button>` : ""}
      <div class="sec">Today's dispatches</div>
      <div class="card">${(d.dispatches || []).map((x) => `<a class="list-item" href="#/dispatch/${x.id}">
        <div class="meta"><div class="title">${esc(x.slip_no)}</div><div class="sub">${esc(x.party)} · ${esc(x.vehicle)} · ${esc(x.time)}</div></div>
        <div><div class="qty">${esc(x.quantity)}</div><span class="chip ${x.status.toLowerCase()}">${esc(x.status)}</span></div></a>`).join("") || "<div class='empty'>No slips today</div>"}</div>
    </main>`;
    bindTop();
    const goScan = document.getElementById("goScan");
    if (goScan) goScan.onclick = () => go("/scan");
  }

  async function renderDispatch(id) {
    const d = await api("/api/mobile/dispatch/" + id + "/");
    navOn("home");
    if (!d.ok) { root.innerHTML = topbar() + `<main class="page"><div class="err-banner">${esc(d.error)}</div></main>`; bindTop(); return; }
    const confirm = state.boot && state.boot.nav && state.boot.nav.scan && d.can_dispatch;
    root.innerHTML = topbar() + `<main class="page"><div class="card">${slipCard(d)}${impactHtml(d)}
      <div class="row"><div class="lbl">Status</div><div class="val"><span class="chip ${(d.mobile_status || "").toLowerCase()}">${esc(d.mobile_status || d.status_display)}</span></div></div>
    </div>
    ${confirm ? `<button class="btn scan-cta" id="confirmBtn">CONFIRM DISPATCH</button>` : ""}
    ${d.gated ? `<div class="muted">Processed ${esc(d.gated_by || "")} ${esc((d.gated_at || "").slice(0, 16))}</div>` : ""}
    </main>`;
    bindTop();
    const btn = document.getElementById("confirmBtn");
    if (confirm && btn) {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const res = await api("/api/gate/scan/", { method: "POST", body: { slip_no: d.slip_no } });
          if (!res.ok) { btn.disabled = false; return; }
        } catch (e) { btn.disabled = false; return; }
        await renderDispatch(id);
      };
    }
  }

  async function renderParty(id) {
    const d = await api("/api/mobile/party/" + id + "/");
    navOn("more");
    root.innerHTML = topbar() + `<main class="page"><div class="card">
      <div class="slip-no">${esc(d.name)}</div>
      <div class="muted">${esc(d.code)} · ${esc(d.type)}</div>
      <div class="row"><div class="lbl">Balance</div><div class="val big">${esc(d.balance)} ${esc(d.side)}</div></div>
      <div class="row"><div class="lbl">Phone</div><div class="val">${esc(d.phone || "—")}</div></div>
    </div></main>`;
    bindTop();
  }

  function drawChart(canvas, trend) {
    if (state.chart) { try { state.chart.destroy(); } catch (e) {} state.chart = null; }
    if (!window.Chart || !canvas || !trend) return;
    var cfg = {
      type: "bar",
      data: {
        labels: trend.labels || [],
        datasets: [{ data: trend.values || [], backgroundColor: "#0071e3", borderRadius: 6, maxBarThickness: 28 }],
      },
      options: {
        plugins: { legend: { display: false } },
        scales: { x: { grid: { display: false } }, y: { grid: { color: "#e8e8ed" }, ticks: { display: false } } },
        responsive: true, maintainAspectRatio: false,
      },
    };
    state.chart = new Chart(canvas, window.INR ? INR.moneyChart(cfg) : cfg);
  }

  async function renderAnalytics(section) {
    navOn("analytics");
    section = section || "sales";
    const tabs = ["sales", "purchase", "inventory", "factory", "profit"].map((s) =>
      `<button class="pill ${s === section ? "on" : ""}" data-sec="${s}">${s}</button>`
    ).join("");
    let body = `<div class="tabs">${tabs}</div>`;
    let d = null;
    try {
      d = await api("/api/mobile/analytics/?section=" + encodeURIComponent(section));
      if (section === "sales") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Today</div><div class="num">${esc(d.today)}</div></div>
          <div class="kpi"><div class="lbl">This month</div><div class="num">${esc(d.month)}</div></div></div>
          <div class="sec">Trend</div><div class="card"><canvas class="chart" id="c"></canvas></div>
          <div class="sec">Top customers</div><div class="card">${(d.customers || []).map((c) => `<div class="row"><div class="lbl">${esc(c.name)}</div><div class="val">${esc(c.total)}</div></div>`).join("")}</div>
          <div class="sec">Top products</div><div class="card">${(d.products || []).map((c) => `<div class="row"><div class="lbl">${esc(c.name)}</div><div class="val">${esc(c.total)}</div></div>`).join("")}</div>`;
      } else if (section === "purchase") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Today</div><div class="num">${esc(d.today)}</div></div>
          <div class="kpi"><div class="lbl">This month</div><div class="num">${esc(d.month)}</div></div></div>
          <div class="sec">Trend</div><div class="card"><canvas class="chart" id="c"></canvas></div>
          <div class="sec">Supplier spend</div><div class="card">${(d.suppliers || []).map((c) => `<div class="row"><div class="lbl">${esc(c.name)}</div><div class="val">${esc(c.total)}</div></div>`).join("")}</div>`;
      } else if (section === "inventory") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Raw qty</div><div class="num">${esc(d.raw_qty)}</div></div>
          <div class="kpi"><div class="lbl">Finished qty</div><div class="num">${esc(d.finished_qty)}</div></div>
          <div class="kpi"><div class="lbl">Low stock</div><div class="num">${esc(d.low)}</div></div></div>
          <div class="card">${(d.movement || []).map((m) => `<div class="row"><div class="lbl">${esc(m.label)}</div><div class="val">${esc(m.qty)}</div></div>`).join("")}</div>`;
      } else if (section === "factory") {
        body += factoryBlock("Raw material", d.raw) + factoryBlock("Finished goods", d.finished);
      } else if (section === "profit") {
        body += `<div class="kpis">
          <div class="kpi"><div class="lbl">Revenue</div><div class="num">${esc(d.revenue)}</div></div>
          <div class="kpi"><div class="lbl">Cost</div><div class="num">${esc(d.cost)}</div></div>
          <div class="kpi"><div class="lbl">Gross</div><div class="num">${esc(d.gross)}</div></div>
          <div class="kpi"><div class="lbl">Margin</div><div class="num">${esc(d.margin)}</div></div></div>
          <div class="card"><div class="row"><div class="lbl">Leakage (negative SKUs)</div><div class="val">${esc(d.leakage)}</div></div>
          <p class="muted">${esc(d.note || "")}</p></div>`;
      }
    } catch (e) {
      body += `<div class="empty">${esc(e.message || "No access")}</div>`;
    }
    root.innerHTML = topbar() + `<main class="page">${body}</main>`;
    bindTop();
    root.querySelectorAll("[data-sec]").forEach((b) => { b.onclick = () => go("/analytics/" + b.dataset.sec); });
    if (d && d.trend) drawChart(document.getElementById("c"), d.trend);
  }

  async function renderReports() {
    navOn("reports");
    const range = new URLSearchParams(location.hash.split("?")[1] || "").get("range") || "today";
    const kind = parts()[1] || "";
    const d = await api("/api/mobile/reports/?range=" + encodeURIComponent(range) + (kind ? "&kind=" + encodeURIComponent(kind) : ""));
    const pills = ["today", "yesterday", "week", "month"].map((r) =>
      `<button class="pill ${r === d.range ? "on" : ""}" data-range="${r}">${r === "week" ? "This week" : r === "month" ? "This month" : r}</button>`
    ).join("");
    const cards = (d.cards || []).map((c) => `<a class="list-item" href="#/reports/${c.key}">
      <div class="meta"><div class="title">${esc(c.label)}</div></div></a>`).join("");
    let extra = "";
    if (d.summary && d.summary.title) {
      extra = `<div class="card"><div class="sec" style="margin:0">${esc(d.summary.title)}</div>
        <div class="slip-no">${esc(d.summary.total)}</div>
        ${d.cards.filter((c) => c.key === kind && c.view_url).map((c) =>
          `<a class="btn secondary" style="margin-top:10px" href="${esc(c.view_url)}">View</a>
           <a class="btn secondary" style="margin-top:8px" href="${esc(c.csv_url)}">Excel / CSV</a>`).join("")}
      </div>`;
    }
    root.innerHTML = topbar() + `<main class="page"><div class="tabs">${pills}</div>${extra}<div class="card">${cards}</div></main>`;
    bindTop();
    root.querySelectorAll("[data-range]").forEach((b) => {
      b.onclick = () => { location.hash = "#/reports" + (kind ? "/" + kind : "") + "?range=" + b.dataset.range; };
    });
  }

  async function renderSearch() {
    navOn("more");
    root.innerHTML = topbar() + `<main class="page">
      <input class="search-box" id="q" placeholder="Search slips, parties, products…" autofocus>
      <div id="results"></div>
    </main>`;
    bindTop();
    const q = document.getElementById("q");
    let t = 0;
    async function run() {
      const d = await api("/api/mobile/search/?q=" + encodeURIComponent(q.value.trim()));
      document.getElementById("results").innerHTML = (d.groups || []).map((g) =>
        `<div class="group-h">${esc(g.label)}</div><div class="card">${g.items.map((i) =>
          `<a class="list-item" href="#${esc(i.route)}"><div class="meta"><div class="title">${esc(i.title)}</div><div class="sub">${esc(i.subtitle)}</div></div></a>`
        ).join("")}</div>`
      ).join("") || (q.value.trim() ? "<div class='empty'>No matches</div>" : "");
    }
    q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(run, 180); });
  }

  async function renderNotes(tab) {
    navOn("home");
    tab = tab || "all";
    const d = await api("/api/mobile/notifications/?tab=" + encodeURIComponent(tab));
    const pills = ["all", "unread", "critical", "action"].map((t) =>
      `<button class="pill ${t === tab ? "on" : ""}" data-tab="${t}">${t === "action" ? "Action required" : t}</button>`
    ).join("");
    const rows = (d.notifications || []).map((n) => `<a class="note ${n.unread ? "unread" : ""}" href="#${esc(n.route)}" data-id="${n.id}">
      <span class="dot ${esc(n.priority)}"></span>
      <div class="meta"><div class="title">${esc(n.title)}</div><div class="sub">${esc(n.message)}</div>
      <div class="muted">${esc(n.category)} · ${esc(n.at)}</div></div>
    </a>`).join("") || "<div class='empty'>No notifications</div>";
    root.innerHTML = topbar() + `<main class="page"><div class="tabs">${pills}</div>
      <button class="btn secondary" id="readAll">Mark all read</button>
      <div class="card">${rows}</div></main>`;
    bindTop();
    root.querySelectorAll("[data-tab]").forEach((b) => { b.onclick = () => go("/notifications/" + b.dataset.tab); });
    document.getElementById("readAll").onclick = async () => { await api("/api/mobile/notifications/read-all/", { method: "POST", body: {} }); tick(); };
    root.querySelectorAll(".note").forEach((a) => {
      a.addEventListener("click", () => { api("/api/mobile/notifications/" + a.dataset.id + "/read/", { method: "POST", body: {} }); });
    });
  }

  async function renderPrefs() {
    navOn("more");
    const d = await api("/api/mobile/notifications/prefs/");
    const rows = Object.keys(d.channels || {}).map((k) => {
      const c = d.channels[k];
      return `<div class="pref"><div><div class="title">${esc((d.labels && d.labels[k]) || k)}</div>
        <div class="muted">In-app</div></div>
        <button class="toggle ${c.in_app ? "on" : ""}" data-kind="${esc(k)}"><i></i></button></div>`;
    }).join("");
    root.innerHTML = topbar() + `<main class="page"><div class="sec">Notification settings</div>
      <div class="card">${rows || "<div class='empty'>No notification grants</div>"}
      <p class="muted">${esc(d.push_note || "")}</p></div></main>`;
    bindTop();
    root.querySelectorAll(".toggle").forEach((b) => {
      b.onclick = async () => {
        const kind = b.dataset.kind;
        d.channels[kind].in_app = !d.channels[kind].in_app;
        b.classList.toggle("on", d.channels[kind].in_app);
        await api("/api/mobile/notifications/prefs/", { method: "POST", body: { channels: d.channels } });
      };
    });
  }

  async function renderMore() {
    navOn("more");
    const b = state.boot || {};
    const nav = b.nav || {};
    const items = [];
    if (nav.search) items.push(["/search", "Search"]);
    if (nav.stock) items.push(["/stock", "Stock"]);
    if (nav.dispatches) items.push(["/dispatches", "Today's dispatches"]);
    if (nav.notifications) items.push(["/notifications", "Notifications"]);
    if (nav.notifications) items.push(["/settings/notifications", "Notification settings"]);
    items.push(["logout", "Sign out"]);
    const chooseHref = (cfg && cfg.choose) || "/choose/";
    root.innerHTML = topbar() + `<main class="page">
      <div class="card"><div class="slip-no">${esc((b.user && b.user.name) || "")}</div>
      <div class="muted">${esc(b.company || "")}${b.user && b.user.is_owner ? " · Owner" : ""}</div></div>
      <div class="card">${items.map(([href, label]) => href === "logout"
        ? `<form method="post" action="${cfg.logout}"><input type="hidden" name="csrfmiddlewaretoken" value="${csrf()}"><button class="list-item" style="width:100%;background:none;border:0;padding:12px 0"><div class="title">Sign out</div></button></form>`
        : `<a class="list-item" href="#${href}"><div class="title">${esc(label)}</div></a>`).join("")}
      <a class="list-item" href="${chooseHref}"><div class="title">Desktop experience</div></a></div>
    </main>`;
    bindTop();
  }

  async function tick() {
    const p = parts();
    const head = p[0] || "";
    if (head !== "scan") stopCamera();
    try {
      if (!head) await renderHome();
      else if (head === "scan") await renderScan();
      else if (head === "analytics") await renderAnalytics(p[1]);
      else if (head === "reports") await renderReports();
      else if (head === "stock") await renderStock(p[1]);
      else if (head === "dispatches") await renderDispatches();
      else if (head === "dispatch") await renderDispatch(p[1]);
      else if (head === "party") await renderParty(p[1]);
      else if (head === "search") await renderSearch();
      else if (head === "notifications") await renderNotes(p[1]);
      else if (head === "settings") await renderPrefs();
      else if (head === "more") await renderMore();
      else await renderHome();
    } catch (e) {
      root.innerHTML = topbar() + `<main class="page"><div class="err-banner">${esc(e.message || "Error")}</div></main>`;
      bindTop();
    }
  }

  async function boot() {
    try {
      state.boot = await api("/api/mobile/bootstrap/");
    } catch (e) {
      root.innerHTML = `<main class="page"><div class="err-banner">Sign in required</div>
        <a class="btn" href="${cfg.login}">Login</a></main>`;
      return;
    }
    const nav = state.boot.nav || {};
    const bar = document.getElementById("tabbar");
    const tabs = [];
    if (nav.home) tabs.push(`<a data-tab="home" href="#/">Home</a>`);
    if (nav.analytics) tabs.push(`<a data-tab="analytics" href="#/analytics">Analytics</a>`);
    else tabs.push(`<span></span>`);
    if (nav.scan) tabs.push(`<a class="scan-fab" data-tab="scan" href="#/scan">SCAN</a>`);
    else tabs.push(`<span></span>`);
    if (nav.reports) tabs.push(`<a data-tab="reports" href="#/reports">Reports</a>`);
    else tabs.push(`<span></span>`);
    tabs.push(`<a data-tab="more" href="#/more">More</a>`);
    bar.innerHTML = tabs.join("");
    window.addEventListener("hashchange", tick);
    window.addEventListener("online", () => { setNet("synced"); tick(); });
    window.addEventListener("offline", () => setNet("offline"));
    if ("serviceWorker" in navigator) {
      const ver = cfg.asset || "3";
      navigator.serviceWorker.getRegistrations().then((regs) => {
        return Promise.all(regs.map((r) => {
          const url = (r.active && r.active.scriptURL) || "";
          if (url.indexOf("/app/sw.js") >= 0 && url.indexOf("v=" + ver) < 0) {
            return r.unregister();
          }
          return null;
        }));
      }).then(() => navigator.serviceWorker.register("/app/sw.js?v=" + ver, { scope: "/app/" })).catch(() => {});
    }
    tick();
  }

  boot();
})();
