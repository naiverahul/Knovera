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
      onlineAtScan: !!opts.onlineAtScan,
    });
  }

  function csrf() {
    const m = document.cookie.match(/csrftoken=([^;]+)/);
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
    deviceId: deviceId,
    verifySnapshot: verifySnapshot,
    startRefresh: startRefresh,
    refresh: refresh,
    findSlip: findSlip,
    enqueue: enqueue,
    queuedFor: queuedFor,
    sessionAlive: function () { return sessionOk; },
    markSession: function (ok) { sessionOk = !!ok; },
  };
})(typeof self !== "undefined" ? self : window);
