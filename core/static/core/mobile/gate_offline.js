(function (g) {
  const DB_NAME = "knovera-gate";
  const DB_VER = 1;
  const CACHE_MS = 5 * 60 * 1000;
  const MISS = "QR read. Cannot confirm — no slip data on this phone.";
  const STALE = "QR read. Cannot confirm — slip data on this phone is stale.";
  const SESSION = "QR read. Cannot confirm — sign in to sync.";
  const WAITING = "waiting for sync";
  const DEVICE_KEY = "knovera-device-id";

  let dbp = null;
  let pubkey = "";
  let sessionOk = false;
  let cacheTimer = 0;

  function deviceId() {
    let id = "";
    try { id = localStorage.getItem(DEVICE_KEY) || ""; } catch (e) {}
    if (!id) {
      id = (g.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now());
      try { localStorage.setItem(DEVICE_KEY, id); } catch (e) {}
    }
    return id;
  }

  function openDb() {
    if (dbp) return dbp;
    dbp = new Promise(function (resolve, reject) {
      const req = indexedDB.open(DB_NAME, DB_VER);
      req.onupgradeneeded = function () {
        const db = req.result;
        if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta");
        if (!db.objectStoreNames.contains("events")) {
          const ev = db.createObjectStore("events", { keyPath: "localEventId" });
          ev.createIndex("qrToken", "qrToken", { unique: false });
          ev.createIndex("status", "status", { unique: false });
        }
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { reject(req.error); };
    });
    return dbp;
  }

  function txDone(tx) {
    return new Promise(function (resolve, reject) {
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { reject(tx.error); };
      tx.onabort = function () { reject(tx.error); };
    });
  }

  function sortKeys(v) {
    if (Array.isArray(v)) return v.map(sortKeys);
    if (v && typeof v === "object") {
      const o = {};
      Object.keys(v).sort().forEach(function (k) { o[k] = sortKeys(v[k]); });
      return o;
    }
    return v;
  }

  function canonical(obj) {
    return new TextEncoder().encode(JSON.stringify(sortKeys(obj)));
  }

  function b64ToBuf(s) {
    const bin = atob(s);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function verifySnapshot(body, keyB64) {
    if (!body || !keyB64 || !g.crypto || !crypto.subtle) return false;
    const payload = {
      issued_at: body.issued_at,
      expires_at: body.expires_at,
      slips: body.slips || [],
    };
    try {
      const key = await crypto.subtle.importKey(
        "raw",
        b64ToBuf(keyB64),
        { name: "Ed25519" },
        false,
        ["verify"]
      );
      return await crypto.subtle.verify(
        { name: "Ed25519" },
        key,
        b64ToBuf(body.signature || ""),
        canonical(payload)
      );
    } catch (e) {
      return false;
    }
  }

  function expired(iso) {
    if (!iso) return true;
    const t = Date.parse(iso);
    return !t || t <= Date.now();
  }

  async function saveSnapshot(body) {
    const db = await openDb();
    const tx = db.transaction("meta", "readwrite");
    tx.objectStore("meta").put(body, "snapshot");
    await txDone(tx);
  }

  async function loadSnapshot() {
    const db = await openDb();
    return new Promise(function (resolve, reject) {
      const tx = db.transaction("meta", "readonly");
      const req = tx.objectStore("meta").get("snapshot");
      req.onsuccess = function () { resolve(req.result || null); };
      req.onerror = function () { reject(req.error); };
    });
  }

  function normToken(raw) {
    return String(raw || "").replace(/-/g, "").toLowerCase();
  }

  async function findSlip(raw) {
    const snap = await loadSnapshot();
    if (!snap || !snap.slips) return { reason: "miss" };
    if (!sessionOk) return { reason: "session" };
    if (expired(snap.expires_at)) return { reason: "stale" };
    const token = normToken(raw);
    const slipNo = String(raw || "").trim().toUpperCase();
    const hit = snap.slips.find(function (s) {
      return normToken(s.qr_token) === token || String(s.slip_no || "").toUpperCase() === slipNo;
    });
    if (!hit) return { reason: "miss" };
    return { reason: "ok", slip: hit, expires_at: snap.expires_at };
  }

  async function putEvent(ev) {
    const db = await openDb();
    const tx = db.transaction("events", "readwrite");
    tx.objectStore("events").put(ev);
    await txDone(tx);
    return ev;
  }

  async function queuedFor(qrToken) {
    const db = await openDb();
    return new Promise(function (resolve, reject) {
      const tx = db.transaction("events", "readonly");
      const req = tx.objectStore("events").index("qrToken").getAll(qrToken);
      req.onsuccess = function () {
        const rows = req.result || [];
        resolve(rows.find(function (r) { return r.status === "QUEUED" || r.status === "SYNCING"; }) || null);
      };
      req.onerror = function () { reject(req.error); };
    });
  }

  async function enqueue(opts) {
    opts = opts || {};
    const existing = await queuedFor(opts.qrToken);
    if (existing) return existing;
    const localEventId = (g.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now());
    const id = deviceId();
    return putEvent({
      localEventId: localEventId,
      idempotencyKey: id + ":" + localEventId,
      qrToken: opts.qrToken,
      dispatchId: opts.dispatchId,
      scannedAt: new Date().toISOString(),
      status: "QUEUED",
      syncAttempts: 0,
      lastError: "",
      decoder: opts.decoder || "",
      onlineAtScan: healthOk,
      nextRetryAt: 0,
    });
  }

  const BACKOFF_MS = [5000, 30000, 120000, 600000];
  const HEALTH_MS = 15000;
  const SCAN_MS = 15000;

  let onNet = null;
  let onEvent = null;
  let healthOk = false;
  let healthTimer = 0;
  let syncTimer = 0;
  let flushing = false;

  function backoffMs(attempts) {
    const i = Math.max(0, Math.min(attempts, BACKOFF_MS.length - 1));
    return BACKOFF_MS[i];
  }

  async function allEvents() {
    const db = await openDb();
    return new Promise(function (resolve, reject) {
      const tx = db.transaction("events", "readonly");
      const req = tx.objectStore("events").getAll();
      req.onsuccess = function () { resolve(req.result || []); };
      req.onerror = function () { reject(req.error); };
    });
  }

  async function pendingEvents() {
    const rows = await allEvents();
    return rows.filter(function (r) { return r.status === "QUEUED" || r.status === "SYNCING"; });
  }

  async function emitNet() {
    if (!onNet) return;
    const n = (await pendingEvents()).length;
    if (!sessionOk && n) onNet("session", n);
    else if (!healthOk) onNet("offline");
    else if (n || flushing) onNet("syncing");
    else onNet("synced");
  }

  async function postScan(ev, extra) {
    extra = extra || {};
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(function () { ctrl.abort(); }, SCAN_MS) : 0;
    try {
      const r = await fetch("/api/gate/scan/", {
        method: "POST",
        credentials: "same-origin",
        signal: ctrl ? ctrl.signal : undefined,
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrf(),
          "Idempotency-Key": ev.idempotencyKey,
        },
        body: JSON.stringify({
          qr_token: ev.qrToken,
          slip_no: extra.slip_no || "",
          decoder: ev.decoder || "",
          device_label: deviceId(),
          scanned_at: ev.scannedAt,
        }),
      });
      let data = {};
      try { data = await r.json(); } catch (e) { data = {}; }
      return { http: r.status, data: data, timeout: false };
    } catch (e) {
      const timeout = !!(e && (e.name === "AbortError" || e.name === "TimeoutError"));
      return { http: 0, data: {}, timeout: timeout };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  async function applySyncResult(ev, out) {
    if (out.timeout || out.http === 0 || out.http >= 500) {
      ev.status = "QUEUED";
      ev.syncAttempts = (ev.syncAttempts || 0) + 1;
      ev.lastError = "";
      ev.nextRetryAt = Date.now() + backoffMs(ev.syncAttempts - 1);
      await putEvent(ev);
      return ev;
    }
    if (out.http === 401) {
      sessionOk = false;
      healthOk = false;
      ev.status = "QUEUED";
      await putEvent(ev);
      return ev;
    }
    if (out.http === 409 || out.http === 404) {
      ev.status = "ERROR";
      ev.lastError = (out.data && (out.data.error || out.data.detail)) || "Rejected";
      await putEvent(ev);
      return ev;
    }
    if (out.http === 200 && out.data && out.data.ok) {
      ev.status = "SYNCED";
      ev.lastError = "";
      ev.alreadyGated = !!out.data.already_gated && !out.data.stock_reduced;
      ev.stockReduced = !!out.data.stock_reduced;
      await putEvent(ev);
      if (onEvent) onEvent(ev);
      return ev;
    }
    ev.status = "QUEUED";
    ev.syncAttempts = (ev.syncAttempts || 0) + 1;
    ev.nextRetryAt = Date.now() + backoffMs(ev.syncAttempts - 1);
    await putEvent(ev);
    return ev;
  }

  async function flush() {
    if (flushing || !sessionOk) return;
    flushing = true;
    await emitNet();
    try {
      const rows = await pendingEvents();
      const now = Date.now();
      for (let i = 0; i < rows.length; i++) {
        const ev = rows[i];
        if (ev.nextRetryAt && ev.nextRetryAt > now) continue;
        ev.status = "SYNCING";
        await putEvent(ev);
        const out = await postScan(ev);
        await applySyncResult(ev, out);
        if (!sessionOk) break;
      }
    } finally {
      flushing = false;
      await emitNet();
    }
  }

  async function pingHealth() {
    try {
      const r = await fetch("/api/gate/health/", {
        credentials: "same-origin",
        headers: { "X-CSRFToken": csrf() },
      });
      if (r.status === 401) {
        sessionOk = false;
        healthOk = false;
        await emitNet();
        return false;
      }
      healthOk = r.ok;
    } catch (e) {
      healthOk = false;
    }
    await emitNet();
    if (healthOk) flush();
    return healthOk;
  }

  function startNetwork(cb, extra) {
    onNet = cb || null;
    onEvent = (extra && extra.onEvent) || null;
    pingHealth();
    if (healthTimer) clearInterval(healthTimer);
    healthTimer = setInterval(pingHealth, HEALTH_MS);
    if (syncTimer) clearInterval(syncTimer);
    syncTimer = setInterval(flush, 5000);
  }

  function csrf() {
    const name = window.__CSRF_COOKIE_NAME__ || "csrftoken";
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const m = document.cookie.match(new RegExp("(?:^|; )" + escaped + "=([^;]+)"));
    return (m && decodeURIComponent(m[1])) || (g.KNOVERA && g.KNOVERA.csrf) || "";
  }

  async function refresh() {
    if (!pubkey) return false;
    try {
      const r = await fetch("/api/gate/pending-cache/", {
        credentials: "same-origin",
        headers: { "X-CSRFToken": csrf() },
      });
      if (r.status === 401) {
        sessionOk = false;
        emitNet();
        return false;
      }
      if (!r.ok) return false;
      const body = await r.json();
      const ok = await verifySnapshot(body, pubkey);
      if (!ok) return false;
      sessionOk = true;
      await saveSnapshot(body);
      return true;
    } catch (e) {
      return false;
    }
  }

  function startRefresh(keyB64) {
    pubkey = keyB64 || "";
    sessionOk = !!pubkey;
    if (!pubkey) return;
    refresh();
    if (cacheTimer) clearInterval(cacheTimer);
    cacheTimer = setInterval(refresh, CACHE_MS);
    g.addEventListener("focus", refresh);
    g.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") refresh();
    });
  }

  g.KnoveraGateOffline = {
    MISS: MISS,
    STALE: STALE,
    SESSION: SESSION,
    WAITING: WAITING,
    CACHE_MS: CACHE_MS,
    BACKOFF_MS: BACKOFF_MS,
    HEALTH_MS: HEALTH_MS,
    SCAN_MS: SCAN_MS,
    deviceId: deviceId,
    verifySnapshot: verifySnapshot,
    startRefresh: startRefresh,
    startNetwork: startNetwork,
    pingHealth: pingHealth,
    flush: flush,
    postScan: postScan,
    applySyncResult: applySyncResult,
    refresh: refresh,
    findSlip: findSlip,
    enqueue: enqueue,
    queuedFor: queuedFor,
    pendingEvents: pendingEvents,
    sessionAlive: function () { return sessionOk; },
    markSession: function (ok) { sessionOk = !!ok; },
    isReachable: function () { return healthOk; },
  };
})(typeof self !== "undefined" ? self : window);
