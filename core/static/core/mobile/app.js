/* Orflax ERP mobile SPA. Prototype chrome. Real /api/mobile/* + /api/gate/*. */
(function () {
  const cfg = window.KNOVERA || {};
  const root = document.getElementById("app");
  const navEl = document.getElementById("tabbar");
  const toastEl = document.getElementById("toast");
  const state = {
    boot: null,
    net: navigator.onLine ? "synced" : "offline",
    scan: { stream: null, raf: 0, loop: null, torch: false, pending: null, mode: "idle", error: "", busy: false, decoder: "" },
    chart: null,
    flash: "",
    draft: null,
    busy: false,
  };
  const navState = { stack: ["/"], current: "/" };
  let navBusy = false;

  function csrf() {
    const name = window.__CSRF_COOKIE_NAME__ || "csrftoken";
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const m = document.cookie.match(new RegExp("(?:^|; )" + escaped + "=([^;]+)"));
    return (m && decodeURIComponent(m[1])) || cfg.csrf || "";
  }
  function can(key) {
    const b = state.boot || {};
    if (b.nav && b.nav[key]) return true;
    return (b.keys || []).indexOf(key) >= 0;
  }
  function hasNav(key) {
    return !!(state.boot && state.boot.nav && state.boot.nav[key]);
  }
  function chromeIcons(opts) {
    opts = opts || {};
    let html = "";
    if (opts.bell !== false && hasNav("notifications")) html += iconBell();
    if (opts.search === true && hasNav("search")) html += iconSearch(opts.searchHref);
    return html;
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function toast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    setTimeout(() => toastEl.classList.remove("show"), 2200);
  }
  function setNet(s, n) {
    state.net = s;
    const el = document.getElementById("net");
    if (!el) return;
    if (s === "session") {
      const count = n || 0;
      el.className = "net session";
      el.hidden = false;
      el.textContent = count + " scans waiting — sign in to sync.";
      return;
    }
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
  function httpError(r, data) {
    data = data || {};
    if (r.status === 401) return "Session expired. Please sign in again.";
    if (r.status === 403) return data.detail || data.error || "You don't have permission to perform this action.";
    if (r.status === 404) return data.error || "Not found.";
    if (r.status === 409) return data.error || "This record was changed by another user.";
    if (r.status === 422 || r.status === 400) return data.error || data.detail || "Check the form and try again.";
    if (r.status === 429) return "Too many requests. Try again shortly.";
    if (r.status >= 500) return "Something went wrong. Try again.";
    return data.error || data.detail || "Request failed.";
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
      const err = new Error("No internet connection. Your data could not be loaded.");
      err.offline = true;
      throw err;
    }
    if (opts.method && opts.method !== "GET") setNet("syncing");
    let r;
    try {
      r = await fetch(url, Object.assign({ credentials: "same-origin" }, opts, { headers }));
    } catch (e) {
      if (opts.method && opts.method !== "GET") setNet("failed");
      else if (!navigator.onLine) setNet("waiting");
      const err = new Error("No internet connection. Your data could not be loaded.");
      err.offline = true;
      throw err;
    }
    let data = {};
    try { data = await r.json(); } catch (e) { data = { ok: false, error: "Bad response" }; }
    if (r.status === 403 && data.code === "2fa_setup") {
      setNet("synced");
      location.href = cfg.setup2fa || "/security/2fa/setup/?next=/app/";
      throw new Error(data.detail || "2FA setup required");
    }
    if (r.status === 401) {
      location.href = cfg.login || "/login/?next=/app/";
      throw new Error("Session expired. Please sign in again.");
    }
    if (!r.ok) {
      if (opts.method && opts.method !== "GET") setNet("failed");
      const err = new Error(httpError(r, data));
      err.status = r.status;
      err.data = data;
      throw err;
    }
    if (opts.method && opts.method !== "GET") setNet("synced");
    return data;
  }

  function pathOnly(path) {
    return String(path || "/").split("?")[0];
  }
  function normalizePath(path) {
    path = String(path || "/");
    if (!path.startsWith("/")) path = "/" + path;
    const i = path.indexOf("?");
    const q = i >= 0 ? path.slice(i) : "";
    let p = i >= 0 ? path.slice(0, i) : path;
    p = p.replace(/\/+$/, "") || "/";
    return p + q;
  }
  function sameRoute(a, b) {
    return normalizePath(a) === normalizePath(b);
  }
  function route() {
    const h = (location.hash || "#/").replace(/^#/, "");
    return normalizePath(h.startsWith("/") ? h : "/" + h);
  }
  function parts() {
    return pathOnly(route()).split("/").filter(Boolean);
  }
  function qsFrom(path) {
    const i = String(path).indexOf("?");
    const out = {};
    if (i < 0) return out;
    new URLSearchParams(path.slice(i + 1)).forEach((v, k) => { out[k] = v; });
    return out;
  }
  function qs() { return qsFrom(route()); }
  function withQuery(path, obj) {
    const u = new URLSearchParams();
    Object.keys(obj || {}).forEach((k) => {
      if (obj[k] !== undefined && obj[k] !== null && obj[k] !== "") u.set(k, obj[k]);
    });
    const q = u.toString();
    return q ? path + "?" + q : path;
  }
  function isPrimaryRoot(path) {
    const h = pathOnly(path).slice(1);
    return !h || h === "scan" || h === "stock" || h === "dispatches" || h === "more";
  }
  function fallbackFor(path) {
    const segs = pathOnly(path).split("/").filter(Boolean);
    const h = segs[0] || "";
    if (!h) return "/";
    if (h === "dispatch") return "/dispatches";
    if (h === "stock" && segs[1]) return "/stock";
    if (h === "sales" && segs[1]) return "/sales";
    if (h === "purchases" && segs[1]) return "/purchases";
    if (h === "customers" && segs[1]) return "/customers";
    if (h === "suppliers" && segs[1]) return "/suppliers";
    if (h === "products" && segs[1]) return "/products";
    if (h === "bookings" && segs[1]) return "/bookings";
    if (h === "production" && segs[1]) return "/production";
    if (h === "receipts" && segs[1]) return "/receipts";
    if (h === "payments" && segs[1]) return "/payments";
    if (h === "expenses" && segs[1]) return "/expenses";
    if (h === "reports" && segs[1]) return "/reports";
    if (["customers", "suppliers", "products", "sales", "purchases", "bookings", "production", "receipts", "payments", "expenses", "reports", "analytics", "search", "notifications", "settings", "security", "materials"].indexOf(h) >= 0) {
      return segs[1] ? "/" + h : "/more";
    }
    return "/more";
  }
  function chainFromState() {
    if (history.state && Array.isArray(history.state.chain) && history.state.chain.length) {
      return history.state.chain.slice();
    }
    return navState.stack.length ? navState.stack.slice() : [route()];
  }
  function applyHash(path, mode, chain) {
    path = normalizePath(path);
    const next = "#" + path;
    const url = location.pathname + location.search + next;
    const st = { knovera: true, path, chain: chain.slice() };
    navBusy = true;
    try {
      if (mode === "replace" || location.hash === next) history.replaceState(st, "", url);
      else history.pushState(st, "", url);
    } finally { navBusy = false; }
  }
  function collapseDupes(chain) {
    while (chain.length >= 2 && sameRoute(chain[chain.length - 1], chain[chain.length - 2])) chain.pop();
    return chain;
  }
  function navigate(path, options) {
    options = options || {};
    path = normalizePath(path);
    const current = navState.current || route();
    if (options.reset) {
      navState.stack = [path];
      navState.current = path;
      applyHash(path, "replace", navState.stack);
      tick();
      return;
    }
    if (options.root) {
      const same = sameRoute(current, path);
      navState.stack = [path];
      navState.current = path;
      applyHash(path, isPrimaryRoot(current) ? "replace" : "push", navState.stack);
      if (!same) tick();
      return;
    }
    if (sameRoute(current, path)) { if (options.force) tick(); return; }
    let chain = chainFromState();
    if (!chain.length) chain = [current];
    if (!options.push && pathOnly(current) === pathOnly(path)) {
      chain[chain.length - 1] = path;
      navState.stack = collapseDupes(chain);
      navState.current = path;
      applyHash(path, "replace", navState.stack);
      if (!options.skipRender) tick();
      return;
    }
    if (!options.replace && chain.length >= 2 && sameRoute(chain[chain.length - 2], path)) {
      goBack();
      return;
    }
    if (options.replace) {
      if (chain.length) chain[chain.length - 1] = path;
      else chain = [path];
    } else chain.push(path);
    navState.stack = collapseDupes(chain);
    navState.current = path;
    applyHash(path, options.replace ? "replace" : "push", navState.stack);
    if (!options.skipRender) tick();
  }
  function go(path, options) { navigate(path, options); }
  let skipPopTick = false;
  function goBack(fallback) {
    fallback = fallback ? normalizePath(fallback) : fallbackFor(navState.current || route());
    const chain = chainFromState();
    if (chain.length > 1) {
      const expect = chain[chain.length - 2];
      const before = route();
      skipPopTick = true;
      navBusy = true;
      try { history.back(); } catch (e) {}
      if (sameRoute(route(), before)) {
        const nextChain = chain.slice(0, -1);
        navState.stack = nextChain;
        navState.current = expect;
        history.replaceState({ knovera: true, path: expect, chain: nextChain }, "", location.pathname + location.search + "#" + expect);
      } else if (history.state && Array.isArray(history.state.chain) && history.state.chain.length) {
        navState.stack = history.state.chain.slice();
        navState.current = route();
      } else {
        navState.stack = chain.slice(0, -1);
        navState.current = expect;
        if (!sameRoute(route(), expect)) {
          history.replaceState({ knovera: true, path: expect, chain: navState.stack }, "", location.pathname + location.search + "#" + expect);
        }
      }
      navBusy = false;
      tick();
      setTimeout(function () { skipPopTick = false; }, 50);
      return;
    }
    if (fallback && !sameRoute(route(), fallback)) navigate(fallback, { replace: true });
  }
  function tabFor(path) {
    const h = pathOnly(path).split("/").filter(Boolean)[0] || "";
    if (!h) return "home";
    if (h === "stock") return "stock";
    if (h === "scan") return "scan";
    if (h === "dispatch" || h === "dispatches") return "dispatch";
    return "more";
  }
  function navOn(key) {
    if (!navEl) return;
    navEl.querySelectorAll("a").forEach((el) => el.classList.toggle("on", el.dataset.tab === key));
  }
  function svg(d) {
    return `<svg class="icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">${d}</svg>`;
  }
  const SEARCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>';
  const CLEAR_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
  const CHEVRON_ICON = '<svg class="pick-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
  const SEARCH_META = {
    customers: { title: "Select customer", placeholder: "Customer name or number…", toast: "Customer" },
    suppliers: { title: "Select supplier", placeholder: "Supplier name or number…", toast: "Supplier" },
    products: { title: "Select product", placeholder: "Product name or number…", toast: "Product" },
  };
  const searchMenu = { bg: null, sheet: null, opener: null, onPick: null, fetch: null, loadTimer: 0, closeTimer: 0, activeIndex: -1, items: [] };
  const confirmMenu = { bg: null, sheet: null, closeTimer: 0 };

  function searchBarHtml(opts) {
    opts = opts || {};
    const id = opts.id || "searchQ";
    const ph = esc(opts.placeholder || "Name or number…");
    const val = esc(opts.value || "");
    const extra = opts.autofocus ? " autofocus" : "";
    const controls = opts.controls ? ` aria-controls="${esc(opts.controls)}"` : "";
    return `<div class="search-wrap"><div class="search-bar">
      ${SEARCH_ICON}
      <input id="${id}" type="search" enterkeyhint="search" autocomplete="off" autocorrect="off" spellcheck="false" placeholder="${ph}" value="${val}"${controls}${extra}>
      <button class="search-clear" type="button" data-search-clear="${id}" aria-label="Clear search">${CLEAR_ICON}</button>
    </div></div>`;
  }
  function bindSearchBar(input, onInput) {
    if (!input) return;
    const bar = input.closest(".search-bar");
    const clearBtn = bar && bar.querySelector(".search-clear");
    function syncClear() {
      if (clearBtn) clearBtn.classList.toggle("show", !!(input.value || "").length);
    }
    syncClear();
    input.addEventListener("input", () => { syncClear(); if (onInput) onInput(input); });
    input.addEventListener("search", () => { syncClear(); if (onInput) onInput(input); });
    if (clearBtn) {
      clearBtn.addEventListener("click", (e) => {
        e.preventDefault();
        input.value = "";
        syncClear();
        input.focus();
        if (onInput) onInput(input);
      });
    }
  }
  function refocusSearch(id, keep) {
    if (!keep) return;
    const el = document.getElementById(id);
    if (!el) return;
    el.focus();
    try { const n = (el.value || "").length; el.setSelectionRange(n, n); } catch (e) {}
  }
  function pickHtml(opts) {
    opts = opts || {};
    const has = !!(opts.name);
    const ph = opts.placeholder || "Select";
    return `<button type="button" class="pick${has ? " has-value" : ""}" id="${opts.id}" aria-haspopup="dialog" aria-expanded="false">
      <span class="pick-main">
        <span class="pick-name${has ? "" : " placeholder"}" data-role="name">${esc(opts.name || ph)}</span>
        <span class="pick-code num" data-role="code"${has && opts.code ? "" : " hidden"}>${esc(opts.code || "")}</span>
      </span>
      ${CHEVRON_ICON}
    </button>`;
  }
  function setPick(btn, item, placeholder) {
    if (!btn) return;
    const nameEl = btn.querySelector('[data-role="name"]');
    const codeEl = btn.querySelector('[data-role="code"]');
    if (!item || !item.name) {
      if (nameEl) { nameEl.textContent = placeholder || "Select"; nameEl.classList.add("placeholder"); }
      if (codeEl) { codeEl.hidden = true; codeEl.textContent = ""; }
      btn.classList.remove("has-value");
      btn.removeAttribute("aria-label");
      return;
    }
    if (nameEl) { nameEl.textContent = item.name; nameEl.classList.remove("placeholder"); }
    if (codeEl) {
      codeEl.textContent = item.code || "";
      codeEl.hidden = !item.code;
    }
    btn.classList.add("has-value");
    btn.setAttribute("aria-label", item.name + (item.code ? ", " + item.code : ""));
  }
  function closeSearchMenu() {
    clearTimeout(searchMenu.loadTimer);
    const sh = searchMenu.sheet;
    const bg = searchMenu.bg;
    if (!sh || !sh.classList.contains("open")) {
      searchMenu.onPick = null;
      searchMenu.opener = null;
      return;
    }
    sh.classList.remove("open");
    if (bg) bg.classList.remove("open");
    if (searchMenu.opener) searchMenu.opener.setAttribute("aria-expanded", "false");
    const app = document.getElementById("app");
    const nav = document.getElementById("tabbar");
    if (app) { app.removeAttribute("inert"); app.removeAttribute("aria-hidden"); }
    if (nav) { nav.removeAttribute("inert"); nav.removeAttribute("aria-hidden"); }
    const restore = searchMenu.opener;
    searchMenu.opener = null;
    searchMenu.onPick = null;
    searchMenu.activeIndex = -1;
    const q = document.getElementById("sheetQ");
    if (q) q.blur();
    clearTimeout(searchMenu.closeTimer);
    searchMenu.closeTimer = setTimeout(() => {
      sh.hidden = true;
      if (restore) try { restore.focus(); } catch (e) {}
    }, 220);
  }
  function sheetHits() {
    const box = document.getElementById("sheetResults");
    return box ? Array.prototype.slice.call(box.querySelectorAll(".hit")) : [];
  }
  function setSheetActive(index) {
    const list = sheetHits();
    if (!list.length) return;
    if (index < 0) index = list.length - 1;
    if (index >= list.length) index = 0;
    searchMenu.activeIndex = index;
    const q = document.getElementById("sheetQ");
    list.forEach((btn, i) => {
      const on = i === searchMenu.activeIndex;
      btn.setAttribute("aria-selected", on ? "true" : "false");
      if (on) {
        btn.focus();
        if (q) q.setAttribute("aria-activedescendant", btn.id);
      }
    });
  }
  function showSheetLoading() {
    const status = document.getElementById("sheetStatus");
    const box = document.getElementById("sheetResults");
    if (status) status.textContent = "Loading…";
    if (box) {
      box.setAttribute("aria-busy", "true");
      box.innerHTML = `<div class="sheet-skel" aria-busy="true">${[0, 1, 2, 3].map(() =>
        `<div class="skel-row"><div class="skel-bar short"></div><div class="skel-bar code"></div></div>`).join("")}</div>`;
    }
  }
  function showSheetError(msg) {
    const status = document.getElementById("sheetStatus");
    const box = document.getElementById("sheetResults");
    if (status) status.textContent = "";
    if (!box) return;
    box.removeAttribute("aria-busy");
    box.innerHTML = `<div class="state-panel is-error">
      <p class="state-title">Couldn’t load results</p>
      <p class="state-body">${esc(msg || "Check the connection, then try again.")}</p>
      <button type="button" class="btn secondary" id="sheetRetry" style="width:auto;margin:0 auto;min-width:120px">Retry</button>
    </div>`;
    const retry = document.getElementById("sheetRetry");
    if (retry) {
      retry.onclick = () => { showSheetLoading(); runSheetSearch(); };
      retry.focus();
    }
  }
  function showSheetEmpty(term) {
    const status = document.getElementById("sheetStatus");
    const box = document.getElementById("sheetResults");
    if (status) status.textContent = "0 matches";
    if (!box) return;
    box.removeAttribute("aria-busy");
    const detail = term
      ? "No name or number matches “" + esc(term) + "”."
      : "Nothing to show for this list.";
    box.innerHTML = `<div class="state-panel">
      <p class="state-title">No matches</p>
      <p class="state-body">${detail}</p>
      ${term ? `<button type="button" class="btn secondary" id="sheetClearEmpty" style="width:auto;margin:0 auto;min-width:120px">Clear search</button>` : ""}
    </div>`;
    const c = document.getElementById("sheetClearEmpty");
    if (c) c.onclick = () => {
      const q = document.getElementById("sheetQ");
      if (q) {
        q.value = "";
        const bar = q.closest(".search-bar");
        const cl = bar && bar.querySelector(".search-clear");
        if (cl) cl.classList.remove("show");
        q.focus();
      }
      showSheetLoading();
      runSheetSearch();
    };
  }
  function paintSheetHits(term) {
    const status = document.getElementById("sheetStatus");
    const box = document.getElementById("sheetResults");
    searchMenu.activeIndex = -1;
    const items = searchMenu.items || [];
    if (!items.length) { showSheetEmpty(term); return; }
    if (status) status.textContent = items.length + (items.length === 1 ? " match" : " matches");
    if (!box) return;
    box.removeAttribute("aria-busy");
    box.innerHTML = items.map((item, i) => {
      const name = item.name || item.party || "";
      const code = item.code || item.slip_no || "";
      const id = "hit-" + i + "-" + String(item.id || code || i).replace(/[^a-zA-Z0-9_-]/g, "-");
      return `<button type="button" class="hit" role="option" id="${id}" data-index="${i}" aria-selected="false">
        <span class="hit-name">${esc(name)}</span>
        <span class="hit-code num">${esc(code)}</span>
      </button>`;
    }).join("");
    box.querySelectorAll(".hit").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = searchMenu.items[+btn.dataset.index];
        const pick = searchMenu.onPick;
        closeSearchMenu();
        if (pick && item) pick(item);
      });
    });
  }
  async function runSheetSearch() {
    const q = document.getElementById("sheetQ");
    const term = ((q && q.value) || "").trim();
    if (!searchMenu.fetch) return;
    try {
      const items = await searchMenu.fetch(term);
      searchMenu.items = items || [];
      paintSheetHits(term);
    } catch (e) {
      showSheetError(e.message);
    }
  }
  function ensureSearchMenu() {
    if (searchMenu.sheet && searchMenu.sheet.isConnected) return;
    const bg = document.createElement("button");
    bg.className = "sheet-bg";
    bg.type = "button";
    bg.setAttribute("aria-label", "Dismiss search");
    bg.tabIndex = -1;
    const sh = document.createElement("section");
    sh.className = "sheet";
    sh.id = "searchSheet";
    sh.setAttribute("role", "dialog");
    sh.setAttribute("aria-modal", "true");
    sh.setAttribute("aria-labelledby", "searchTitle");
    sh.hidden = true;
    sh.innerHTML = `<div class="grabber" aria-hidden="true"></div>
      <div class="sheet-head">
        <h2 id="searchTitle">Select</h2>
        <button class="btn ghost" type="button" id="sheetCancel">Cancel</button>
      </div>
      ${searchBarHtml({ id: "sheetQ", placeholder: "Name or number…", controls: "sheetResults" })}
      <div class="status-line" id="sheetStatus" aria-live="polite"></div>
      <div class="sheet-results" id="sheetResults" role="listbox" aria-label="Matches"></div>`;
    document.body.appendChild(bg);
    document.body.appendChild(sh);
    searchMenu.bg = bg;
    searchMenu.sheet = sh;
    bg.addEventListener("click", closeSearchMenu);
    document.getElementById("sheetCancel").addEventListener("click", closeSearchMenu);
    const q = document.getElementById("sheetQ");
    bindSearchBar(q, () => {
      clearTimeout(searchMenu.loadTimer);
      showSheetLoading();
      searchMenu.loadTimer = setTimeout(runSheetSearch, 120);
    });
    q.addEventListener("keydown", (e) => {
      const list = sheetHits();
      if (e.key === "ArrowDown" && list.length) {
        e.preventDefault();
        setSheetActive(searchMenu.activeIndex < 0 ? 0 : searchMenu.activeIndex + 1);
      } else if (e.key === "ArrowUp" && list.length) {
        e.preventDefault();
        setSheetActive(searchMenu.activeIndex < 0 ? list.length - 1 : searchMenu.activeIndex - 1);
      } else if (e.key === "Enter" && searchMenu.activeIndex >= 0 && list[searchMenu.activeIndex]) {
        e.preventDefault();
        list[searchMenu.activeIndex].click();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && searchMenu.sheet && searchMenu.sheet.classList.contains("open")) {
        e.preventDefault();
        closeSearchMenu();
      }
    });
  }
  function openSearchMenu(opts) {
    opts = opts || {};
    ensureSearchMenu();
    clearTimeout(searchMenu.closeTimer);
    searchMenu.onPick = opts.onPick || null;
    searchMenu.fetch = opts.fetch;
    searchMenu.opener = opts.opener || null;
    searchMenu.activeIndex = -1;
    searchMenu.items = [];
    const title = document.getElementById("searchTitle");
    const q = document.getElementById("sheetQ");
    const status = document.getElementById("sheetStatus");
    if (title) title.textContent = opts.title || "Select";
    if (q) {
      q.value = "";
      q.placeholder = opts.placeholder || "Name or number…";
      q.removeAttribute("aria-activedescendant");
      const bar = q.closest(".search-bar");
      const cl = bar && bar.querySelector(".search-clear");
      if (cl) cl.classList.remove("show");
    }
    if (status) status.textContent = "";
    const sh = searchMenu.sheet;
    const bg = searchMenu.bg;
    sh.hidden = false;
    const app = document.getElementById("app");
    const nav = document.getElementById("tabbar");
    if (app) { app.setAttribute("inert", ""); app.setAttribute("aria-hidden", "true"); }
    if (nav) { nav.setAttribute("inert", ""); nav.setAttribute("aria-hidden", "true"); }
    if (searchMenu.opener) searchMenu.opener.setAttribute("aria-expanded", "true");
    showSheetLoading();
    requestAnimationFrame(() => {
      sh.classList.add("open");
      bg.classList.add("open");
    });
    clearTimeout(searchMenu.loadTimer);
    searchMenu.loadTimer = setTimeout(() => {
      runSheetSearch().then(() => { if (q) q.focus(); });
    }, 180);
  }
  function pickParty(kind, cb, opener) {
    const k = kind === "customer" ? "customers" : kind === "supplier" ? "suppliers" : kind;
    const m = SEARCH_META[k] || { title: "Select", placeholder: "Name or number…", toast: "Selected" };
    openSearchMenu({
      title: m.title,
      placeholder: m.placeholder,
      opener: opener,
      fetch: (q) => api("/api/mobile/lookups/?kind=" + encodeURIComponent(k) + "&q=" + encodeURIComponent(q)).then((d) => d.items || []),
      onPick: (item) => { toast(m.toast + " · " + (item.code || item.name)); if (cb) cb(item); },
    });
  }
  function pickProduct(cb, opener) {
    const m = SEARCH_META.products;
    openSearchMenu({
      title: m.title,
      placeholder: m.placeholder,
      opener: opener,
      fetch: (q) => api("/api/mobile/lookups/?kind=products&q=" + encodeURIComponent(q)).then((d) => d.items || []),
      onPick: (item) => { toast(m.toast + " · " + (item.code || item.name)); if (cb) cb(item); },
    });
  }
  function iconSearch(href) {
    return `<a class="icon-btn rel" href="#${href || "/search"}" aria-label="Search">${svg('<circle cx="11" cy="11" r="7"/><path d="M20 20l-3-3"/>')}</a>`;
  }
  function iconBell() {
    const n = (state.boot && state.boot.unread) || 0;
    return `<a class="icon-btn rel" href="#/notifications" aria-label="Notifications">${svg('<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>')}${n ? `<span class="badge">${n > 9 ? "9+" : n}</span>` : ""}</a>`;
  }
  function iconPlus(href) {
    return `<a class="icon-btn" href="#${href}" aria-label="Add">${svg('<path d="M12 5v14M5 12h14"/>')}</a>`;
  }
  function iconShare(id) {
    return `<button type="button" class="icon-btn" id="${id}" aria-label="Share QR">${svg('<path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7"/><path d="M16 6l-4-4-4 4"/><path d="M12 2v14"/>')}</button>`;
  }
  function top(title, opts) {
    opts = opts || {};
    const fallback = normalizePath(opts.fallback || fallbackFor(route()));
    const showBack = opts.back === false ? navState.stack.length > 1 : opts.back !== false;
    const right = opts.right || "";
    return `<header class="topbar brandbar" data-od-id="topbar">
      ${showBack ? `<button type="button" class="icon-btn" data-back data-fallback="${esc(fallback)}" aria-label="Back">${svg('<path d="M15 18l-6-6 6-6"/>')}</button>` : `<span style="width:44px"></span>`}
      <div class="title">${esc(title)}${opts.sub ? `<span class="sub">${esc(opts.sub)}</span>` : ""}</div>
      ${right || `<span style="width:44px"></span>`}
    </header>`;
  }
  function filters(items, active, attr) {
    attr = attr || "data-filter";
    return `<div class="filters">${items.map(([v, l]) =>
      `<button type="button" class="pill ${v === active ? "on" : ""}" ${attr}="${esc(v)}">${esc(l)}</button>`).join("")}</div>`;
  }
  function sticky(label, id) {
    return `<div class="sticky-save"><button class="btn" type="button" id="${id || "saveBtn"}">${esc(label)}</button></div>`;
  }
  function productLine(p, extra) {
    return Object.assign({
      product_id: p.id || p.product_id,
      name: p.name || p.product || "",
      code: p.code || "",
      unit: p.unit || "",
      qty: "1",
    }, extra || {});
  }
  function lineFieldHtml(ln, i, key, opts) {
    opts = opts || {};
    const labels = { qty: "Qty *", rate: opts.rateLabel || "Rate *", disc: "Disc %", gst: "GST %" };
    const steps = { qty: "0.001", rate: "0.01", disc: "any", gst: "any" };
    let meta = "";
    if (key === "qty" && ln.unit) meta = `<span class="qty-meta">${esc(ln.unit)}</span>`;
    return `<div class="field"><label>${esc(labels[key] || key)}${meta ? " " + meta : ""}</label><input data-i="${i}" data-f="${key}" type="number" step="${steps[key] || "any"}" value="${esc(ln[key] == null ? "" : ln[key])}"></div>`;
  }
  function lineCardHtml(ln, i, fields, opts) {
    opts = opts || {};
    fields = fields && fields.length ? fields : ["qty"];
    const has = (k) => fields.indexOf(k) >= 0;
    let body = has("rate")
      ? `<div class="row2">${lineFieldHtml(ln, i, "qty", opts)}${lineFieldHtml(ln, i, "rate", opts)}</div>`
      : lineFieldHtml(ln, i, "qty", opts);
    if (has("disc") || has("gst")) {
      body += `<div class="row2">${has("disc") ? lineFieldHtml(ln, i, "disc", opts) : ""}${has("gst") ? lineFieldHtml(ln, i, "gst", opts) : ""}</div>`;
    }
    if (has("remarks")) {
      body += `<div class="field"><label>Remarks</label><input data-i="${i}" data-f="remarks" type="text" maxlength="200" value="${esc(ln.remarks || "")}"></div>`;
    }
    const stock = opts.stock && (ln.stock != null && ln.stock !== "")
      ? `<div class="meta">On hand ${esc(ln.stock)}${ln.unit ? " " + esc(ln.unit) : ""}</div>` : "";
    return `<div class="card line-card">
      <div class="card-head">
        <div class="h3">${esc(ln.name)}</div>
        <button type="button" class="icon-btn line-remove" data-del="${i}" aria-label="Remove product">${svg('<path d="M6 6l12 12M18 6L6 18"/>')}</button>
      </div>
      ${ln.code ? `<div class="meta num">${esc(ln.code)}</div>` : ""}
      ${stock}${body}
    </div>`;
  }
  function lineCardsHtml(lines, fields, opts) {
    opts = opts || {};
    return (lines || []).map((ln, i) => lineCardHtml(ln, i, fields, opts)).join("") || empty(opts.empty || "Add a product");
  }
  function bindLineCards(lines, paint) {
    root.querySelectorAll("[data-f]").forEach((inp) => {
      inp.oninput = () => { lines[+inp.dataset.i][inp.dataset.f] = inp.value; };
    });
    root.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = () => { lines.splice(+b.dataset.del, 1); paint(); };
    });
  }
  function setPageInert(on) {
    const app = document.getElementById("app");
    const nav = document.getElementById("tabbar");
    if (on) {
      if (app) { app.setAttribute("inert", ""); app.setAttribute("aria-hidden", "true"); }
      if (nav) { nav.setAttribute("inert", ""); nav.setAttribute("aria-hidden", "true"); }
    } else {
      if (app) { app.removeAttribute("inert"); app.removeAttribute("aria-hidden"); }
      if (nav) { nav.removeAttribute("inert"); nav.removeAttribute("aria-hidden"); }
    }
  }
  function closeConfirmSheet() {
    const sh = confirmMenu.sheet;
    const bg = confirmMenu.bg;
    if (!sh || !sh.classList.contains("open")) return;
    sh.classList.remove("open");
    if (bg) bg.classList.remove("open");
    setPageInert(false);
    clearTimeout(confirmMenu.closeTimer);
    confirmMenu.closeTimer = setTimeout(() => { sh.hidden = true; }, 220);
  }
  function ensureConfirmSheet() {
    if (confirmMenu.sheet && confirmMenu.sheet.isConnected) return;
    const bg = document.createElement("button");
    bg.className = "sheet-bg";
    bg.type = "button";
    bg.setAttribute("aria-label", "Dismiss");
    bg.tabIndex = -1;
    const sh = document.createElement("section");
    sh.className = "sheet confirm-sheet";
    sh.id = "confirmSheet";
    sh.setAttribute("role", "dialog");
    sh.setAttribute("aria-modal", "true");
    sh.setAttribute("aria-labelledby", "confirmTitle");
    sh.hidden = true;
    document.body.appendChild(bg);
    document.body.appendChild(sh);
    confirmMenu.bg = bg;
    confirmMenu.sheet = sh;
    bg.addEventListener("click", closeConfirmSheet);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && confirmMenu.sheet && confirmMenu.sheet.classList.contains("open")) {
        e.preventDefault();
        closeConfirmSheet();
      }
    });
  }
  function confirmLines(lines, opts) {
    opts = opts || {};
    if (!lines || !lines.length) {
      toast("Add at least one product");
      return;
    }
    ensureConfirmSheet();
    clearTimeout(confirmMenu.closeTimer);
    const sh = confirmMenu.sheet;
    const bg = confirmMenu.bg;
    sh.innerHTML = `<div class="grabber" aria-hidden="true"></div>
      <div class="sheet-head"><h2 id="confirmTitle">${esc(opts.title || "Check before save")}</h2>
        <button class="btn ghost" type="button" id="confirmNo">Cancel</button></div>
      <div class="confirm-lines">${lines.map((ln) =>
        `<div class="kv"><span class="k">${esc(ln.name)}</span><span class="v num">${esc(ln.qty || "")}${ln.unit ? " " + esc(ln.unit) : ""}</span></div>`
      ).join("")}</div>
      <div class="confirm-actions"><button type="button" class="btn" id="confirmYes">Confirm</button></div>`;
    document.getElementById("confirmNo").onclick = closeConfirmSheet;
    document.getElementById("confirmYes").onclick = () => {
      const yes = document.getElementById("confirmYes");
      if (yes.disabled) return;
      yes.disabled = true;
      closeConfirmSheet();
      if (opts.onOk) opts.onOk();
    };
    sh.hidden = false;
    setPageInert(true);
    requestAnimationFrame(() => {
      sh.classList.add("open");
      bg.classList.add("open");
    });
  }
  function empty(msg) { return `<div class="empty">${esc(msg || "No records found")}</div>`; }
  function skel() {
    return `<main class="page"><div class="sk h"></div><div class="sk"></div><div class="sk"></div><div class="sk h"></div></main>`;
  }
  function failBox(err) {
    const msg = (err && err.message) || "Something went wrong.";
    const retry = err && err.offline;
    return `<div class="offline-card"><div class="err-banner">${esc(msg)}</div>
      ${retry ? `<button class="btn" id="retryBtn">Retry</button>` : `<button class="btn secondary" data-back>Go Back</button>`}</div>`;
  }
  function deskCard(why) {
    return `<a class="desk-card" href="${esc(cfg.choose || "/choose/")}"><div class="ttl">Desktop Experience</div><div class="muted" style="margin-top:4px">${esc(why)}</div></a>`;
  }
  function chipStatus(st) {
    const s = String(st || "").toLowerCase();
    let k = "info";
    if (s.indexOf("low") >= 0 || s.indexOf("pending") >= 0 || s === "ready") k = "warn";
    if (s.indexOf("ok") >= 0 || s.indexOf("paid") >= 0 || s.indexOf("confirm") >= 0 || s === "healthy" || s === "gated") k = "ok";
    if (s.indexOf("cancel") >= 0 || s.indexOf("fail") >= 0) k = "bad";
    return `<span class="chip ${k}">${esc(st)}</span>`;
  }
  function loadMore(meta) {
    if (!meta || !meta.has_next) return "";
    return `<button class="btn secondary" id="moreBtn" style="margin-top:8px">Load more</button>`;
  }
  function bindPills(cb) {
    root.querySelectorAll("[data-filter]").forEach((b) => { b.onclick = () => cb(b.getAttribute("data-filter")); });
  }
  function bindRetry(fn) {
    const b = document.getElementById("retryBtn");
    if (b) b.onclick = fn;
  }

  function resetDraft() {
    state.draft = { kind: "invoice", source: "blank", dispatchId: "", partyId: "", partyName: "", partyCode: "", lines: [], salesman: "" };
  }

  /* ───── HOME ───── */
  async function renderHome() {
    navOn("home");
    root.innerHTML = top("Orflax ERP", { back: false, sub: (state.boot && state.boot.company) || "", right: chromeIcons({ search: true }) }) + skel();
    let data;
    try { data = await api("/api/mobile/home/"); }
    catch (e) { root.innerHTML = top("Orflax ERP", { back: false }) + `<main class="page">${failBox(e)}</main>`; bindRetry(renderHome); return; }
    const b = state.boot || {};
    const order = ["production", "dispatch", "stock_value", "receivables", "payables"];
    const kpis = (data.kpis || []).slice().sort((a, c) => {
      const ia = order.indexOf(a.key); const ib = order.indexOf(c.key);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    const kpiHtml = kpis.map((k) => `<a class="kpi" href="#${esc(k.route || "/")}"><div class="lbl">${esc(k.label)}</div><div class="val">${esc(k.value)}</div></a>`).join("");
    const qa = [];
    if (can("bookings")) qa.push(["/bookings/new", "Book Order"]);
    if (can("dispatch")) qa.push(["/dispatch/new", "Dispatch"]);
    if (can("bills")) qa.push(["/sales/new/choice", "Bill"]);
    if (can("receipts")) qa.push(["/receipts/new", "Receipt"]);
    if (can("production")) qa.push(["/production", "Production"]);
    const attn = (data.attention || []).map((a) => `<div class="card attn"><div class="txt"><strong>${esc(a.title)}</strong></div>
      <a class="btn secondary" style="width:auto;padding:0 14px" href="#${esc(a.route)}">${esc(a.action || "View")}</a></div>`).join("");
    const lows = (data.low_stock || []).map((p) => `<a class="card" href="#/stock/${p.id}" style="display:block">
      <div class="h3">${esc(p.name)}</div><div class="muted">${esc(p.qty)} ${esc(p.unit)}</div></a>`).join("");
    const recent = (data.recent || []).map((r) => `<a class="list-item" href="#${esc(r.route)}"><div class="grow"><div class="t">${esc(r.title)}</div><div class="s">${esc(r.sub)} · ${esc(r.at)}</div></div></a>`).join("");
    root.innerHTML = `${top("Orflax ERP", { back: false, sub: b.company || "", right: chromeIcons({ search: true }) })}
    <section class="home-head">
      <p class="hi">${esc(b.greeting || "Hello")}, ${esc((b.user && b.user.name) || "")}</p>
      <p class="co">${esc(b.date || "")} · ${esc(b.company || "")}</p>
    </section>
    <main class="page">
      ${state.flash ? `<div class="flash">${esc(state.flash)}</div>` : ""}
      ${kpiHtml ? `<div class="sec">Overview</div><div class="kpis">${kpiHtml}</div>` : ""}
      ${qa.length ? `<div class="sec">Quick actions</div><div class="qa">${qa.map((x, i) => `<a href="#${x[0]}"${i === qa.length - 1 && qa.length % 2 ? ` style="grid-column:1/-1"` : ""}>${esc(x[1])}</a>`).join("")}</div>` : ""}
      ${attn ? `<div class="sec">Alerts</div>${attn}` : ""}
      ${lows ? `<div class="sec">Low stock</div>${lows}` : ""}
      ${recent ? `<div class="sec">Recent activity</div><div class="card">${recent}</div>` : ""}
      ${can("customers") ? `<a class="more-link" href="#/customers"><span>Customers</span><span class="arrow">›</span></a>` : ""}
      ${can("products") ? `<a class="more-link" href="#/products"><span>Products</span><span class="arrow">›</span></a>` : ""}
      ${can("expenses") ? `<a class="more-link" href="#/expenses"><span>Expenses & payroll</span><span class="arrow">›</span></a>` : ""}
      ${can("reports") ? `<a class="more-link" href="#/reports"><span>Reports catalog</span><span class="arrow">›</span></a>` : ""}
    </main>`;
    state.flash = "";
  }

  /* ───── SCAN ───── */
  function stopCamera() {
    const s = state.scan;
    if (s.loop) { s.loop.stop(); s.loop = null; }
    if (s.raf) cancelAnimationFrame(s.raf);
    s.raf = 0;
    s.torch = false;
    if (s.stream) s.stream.getTracks().forEach((t) => t.stop());
    s.stream = null;
  }
  function looksUuid(s) {
    return /^[0-9a-f]{32}$/i.test(String(s || "").replace(/-/g, ""));
  }
  function scanBody(raw) {
    const value = (raw || "").trim();
    if (!value) return null;
    return looksUuid(value) || /\/c\/[\w-]+/.test(value) ? { qr_token: value } : { slip_no: value.toUpperCase() };
  }
  function slipCard(d, extra, opts) {
    opts = opts || {};
    const line = (d.lines && d.lines[0]) || {};
    const more = (d.lines && d.lines.length > 1) ? `<div class="muted">+${d.lines.length - 1} more line(s)</div>` : "";
    const codeBtn = opts.showCode
      ? `<button type="button" class="btn secondary code-btn" id="showQr">Show code</button>`
      : "";
    return `<div class="slip-head"><div class="num slip-no">${esc(d.slip_no)}</div>${codeBtn}</div>
      <div class="h2" style="margin:6px 0">${esc(d.party)}</div>
      <div>${esc(line.product || "")}</div>${more}
      <div class="kv"><span class="k">Quantity</span><span class="v">${esc(line.units || "")} ${esc(line.unit || "")}</span></div>
      <div class="kv"><span class="k">Vehicle</span><span class="v">${esc(d.vehicle || "—")}</span></div>
      ${extra || ""}`;
  }
  function qrUrl(id) {
    return "/api/mobile/dispatch/" + id + "/qr/";
  }
  async function qrFile(d) {
    const r = await fetch(qrUrl(d.id), { credentials: "same-origin" });
    if (!r.ok) throw new Error("Could not load QR");
    const blob = await r.blob();
    const name = (d.slip_no || "dispatch") + "-gate-qr.png";
    return new File([blob], name, { type: "image/png" });
  }
  async function shareDispatchQr(d) {
    try {
      const file = await qrFile(d);
      const text = (d.slip_no || "Dispatch") + " — scan at gate";
      if (navigator.canShare && navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: d.slip_no || "Dispatch", text: text });
        return;
      }
      const a = document.createElement("a");
      a.href = URL.createObjectURL(file);
      a.download = file.name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      toast("QR saved");
    } catch (e) {
      if (e && e.name === "AbortError") return;
      toast((e && e.message) || "Share failed");
    }
  }
  function openQrSheet(d) {
    ensureConfirmSheet();
    clearTimeout(confirmMenu.closeTimer);
    const sh = confirmMenu.sheet;
    const bg = confirmMenu.bg;
    sh.innerHTML = `<div class="grabber" aria-hidden="true"></div>
      <div class="sheet-head"><h2 id="confirmTitle">${esc(d.slip_no || "Gate QR")}</h2>
        <button class="btn ghost" type="button" id="qrClose">Close</button></div>
      <div class="qr-frame"><img alt="Gate QR" src="${esc(qrUrl(d.id))}"></div>
      <p class="qr-hint">Scan at gate to fetch this slip</p>
      <div class="confirm-actions"><button type="button" class="btn" id="qrShare">Share QR</button></div>`;
    sh.hidden = false;
    requestAnimationFrame(() => {
      if (bg) bg.classList.add("open");
      sh.classList.add("open");
    });
    setPageInert(true);
    document.getElementById("qrClose").onclick = closeConfirmSheet;
    document.getElementById("qrShare").onclick = () => shareDispatchQr(d);
  }
  function impactHtml(d) {
    return (d.stock_impact || []).map((r) => `<div class="sec">Stock impact · ${esc(r.product)}</div>
      <div class="card impact" style="display:flex;gap:8px">
        <div style="flex:1;text-align:center"><div class="muted">Before</div><b>${esc(r.before)}</b></div>
        <div style="flex:1;text-align:center"><div class="muted">Dispatch</div><b>−${esc(r.dispatch)}</b></div>
        <div style="flex:1;text-align:center"><div class="muted">After</div><b>${esc(r.after)}</b></div>
      </div>`).join("");
  }
  function applyLookup(d, body, decoder) {
    const pending = { body: body, slip: d, decoder: decoder || "", offline: !!d._offline };
    if (!d.ok) {
      state.scan.mode = "error"; state.scan.error = d.error || "Unknown slip"; state.scan.pending = null;
    } else if (d.source === "erp" && !d.gated && !d.can_dispatch) {
      state.scan.mode = "error"; state.scan.error = d.slip_no + ": cannot dispatch — " + d.status_display;
      state.scan.pending = null;
    } else if (d.gated || !d.can_dispatch) {
      state.scan.mode = "already"; state.scan.pending = pending;
    } else {
      state.scan.mode = "preview"; state.scan.pending = pending;
    }
    paintScan();
  }
  async function lookupOffline(raw, body, decoder) {
    const off = window.KnoveraGateOffline;
    if (!off || !off.findSlip) {
      state.scan.mode = "error";
      state.scan.error = "QR read. Cannot confirm — no slip data on this phone.";
      state.scan.pending = null;
      paintScan();
      return;
    }
    const found = await off.findSlip(raw);
    if (found.reason === "session") {
      state.scan.mode = "error"; state.scan.error = off.SESSION; state.scan.pending = null;
    } else if (found.reason === "stale") {
      state.scan.mode = "error"; state.scan.error = off.STALE; state.scan.pending = null;
    } else if (found.reason !== "ok") {
      state.scan.mode = "error"; state.scan.error = off.MISS; state.scan.pending = null;
    } else {
      applyLookup(Object.assign({ ok: true, _offline: true }, found.slip), body, decoder);
    }
    paintScan();
  }
  async function lookupSlip(raw, decoder) {
    const body = scanBody(raw);
    if (!body || state.scan.busy) return;
    state.scan.busy = true;
    state.scan.decoder = decoder || "";
    try {
      const d = await api("/api/gate/lookup/", { method: "POST", body: body });
      applyLookup(d, body, decoder);
    } catch (e) {
      if (e.status === 404) {
        state.scan.mode = "error";
        state.scan.error = (e.data && e.data.error) || "Unknown slip";
        state.scan.pending = null;
        paintScan();
      } else {
        await lookupOffline(raw, body, decoder);
      }
    }
    state.scan.busy = false;
  }
  async function queueOfflineConfirm(p) {
    const off = window.KnoveraGateOffline;
    const slip = p.slip || {};
    if (!off || !off.enqueue) {
      state.scan.mode = "error";
      state.scan.error = "QR read. Cannot confirm — no slip data on this phone.";
      paintScan();
      return;
    }
    if (!off.sessionAlive()) {
      state.scan.mode = "error"; state.scan.error = off.SESSION; paintScan(); return;
    }
    const token = slip.qr_token || (p.body && p.body.qr_token) || "";
    if (!slip.can_dispatch || !slip.id || !token) {
      state.scan.mode = "error"; state.scan.error = off.MISS; paintScan(); return;
    }
    await off.enqueue({
      qrToken: token,
      dispatchId: slip.id,
      decoder: p.decoder || state.scan.decoder || "",
    });
    p.recorded = true;
    state.scan.mode = "queued";
    state.scan.pending = p;
    paintScan();
    scanAck("ok");
    if (off.flush) off.flush();
  }
  function paintConfirmResult(p, d) {
    if (!d.ok) { state.scan.mode = "error"; state.scan.error = d.error || "Rejected"; paintScan(); scanAck("err"); return; }
    if (d.already_gated && !d.stock_reduced) {
      state.scan.mode = (p.recorded || p.offline) ? "other_device" : "already";
      state.scan.pending = { body: p.body, slip: d, recorded: p.recorded, offline: p.offline };
      scanAck(state.scan.mode === "other_device" ? "ok" : "err");
    } else if (d.stock_reduced) {
      state.scan.mode = "success"; state.scan.pending = { body: p.body, slip: d };
      scanAck("ok");
    } else {
      state.scan.mode = (p.recorded || p.offline) ? "other_device" : "already";
      state.scan.pending = { body: p.body, slip: d, recorded: p.recorded, offline: p.offline };
      scanAck("err");
    }
    paintScan();
  }
  async function confirmSlip() {
    const p = state.scan.pending;
    if (!p || !p.body) return;
    const btn = document.getElementById("confirmBtn");
    if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
    const off = window.KnoveraGateOffline;
    if (p.offline || !off || !off.postScan) {
      await queueOfflineConfirm(p);
      return;
    }
    const slip = p.slip || {};
    const token = slip.qr_token || (p.body && p.body.qr_token) || "";
    if (!slip.can_dispatch || !slip.id || !token) {
      await queueOfflineConfirm(p);
      return;
    }
    const ev = await off.enqueue({
      qrToken: token,
      dispatchId: slip.id,
      decoder: p.decoder || state.scan.decoder || "",
    });
    const extra = {};
    if (p.body.slip_no) extra.slip_no = p.body.slip_no;
    const out = await off.postScan(ev, extra);
    if (off.applySyncResult) await off.applySyncResult(ev, out);
    if (out.http === 200 && out.data && out.data.ok) {
      paintConfirmResult(p, out.data);
      return;
    }
    if (out.http === 401) {
      state.scan.mode = "error";
      state.scan.error = off.SESSION;
      paintScan();
      return;
    }
    p.recorded = true;
    state.scan.mode = "queued";
    state.scan.pending = p;
    paintScan();
    scanAck("ok");
    if (off.flush) off.flush();
  }

  function scanAck(kind) {
    try {
      if (navigator.vibrate) navigator.vibrate(kind === "ok" ? 50 : [40, 40, 40]);
    } catch (e) {}
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      const ctx = scanAck.ac || (scanAck.ac = new AC());
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = kind === "ok" ? 880 : 240;
      gain.gain.value = 0.04;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      setTimeout(function () { try { osc.stop(); } catch (e) {} }, 90);
    } catch (e) {}
  }
  function onGateEvent(ev) {
    const p = state.scan.pending;
    if (state.scan.mode !== "queued" || !p || !p.slip) return;
    if (String(p.slip.id) !== String(ev.dispatchId)) return;
    if (ev.stockReduced) {
      state.scan.mode = "success";
      paintScan();
      scanAck("ok");
    } else if (ev.alreadyGated) {
      state.scan.mode = "other_device";
      paintScan();
      scanAck("ok");
    }
  }
  function resetScan() {
    state.scan.mode = "idle"; state.scan.pending = null; state.scan.error = "";
    paintScan(); startCamera();
  }
  function paintScan() {
    if (state.scan.mode !== "idle") stopCamera();
    const mode = state.scan.mode;
    const p = state.scan.pending;
    let body = "";
    if (!hasNav("scan")) {
      body = empty("You don't have permission to scan dispatches.");
    } else if (mode === "idle") {
      body = `<div class="video-wrap"><video id="scanVideo" playsinline autoplay muted></video><div class="scan-frame"></div></div>
        <p class="muted" id="scanHint" style="text-align:center;margin:10px 0">Point camera at the dispatch slip QR</p>
        <button type="button" class="btn secondary" id="torchBtn" hidden>Torch</button>
        ${searchBarHtml({ id: "slipIn", placeholder: "Or type slip no (DS…)" })}
        <button class="btn secondary" id="fetchBtn">Fetch slip</button>`;
    } else if (mode === "preview" && p) {
      body = `<div class="card">${slipCard(p.slip)}${impactHtml(p.slip)}</div>
        <button class="btn" id="confirmBtn">CONFIRM DISPATCH</button>
        <button class="btn secondary" id="nextBtn">Cancel</button>`;
    } else if (mode === "already" && p) {
      const d = p.slip;
      body = `<div class="err-banner">ALREADY PROCESSED</div>
        <div class="card">${slipCard(d)}
          <div class="kv"><span class="k">Processed at</span><span class="v">${esc((d.gated_at || "").replace("T", " ").slice(0, 16))}</span></div>
          <div class="kv"><span class="k">Processed by</span><span class="v">${esc(d.gated_by || "—")}</span></div>
        </div>
        ${d.source === "erp" ? "" : `<a class="btn secondary" href="#/dispatch/${d.id}" style="margin-top:8px;display:flex">View dispatch</a>`}
        <button class="btn" id="nextBtn">SCAN NEXT</button>`;
    } else if (mode === "success" && p) {
      body = `<div class="ok-banner"><div class="giant-ok">OK</div>STOCK UPDATED</div>
        <div class="card">${slipCard(p.slip)}${impactHtml(p.slip)}</div>
        <button class="btn" id="nextBtn">SCAN NEXT</button>`;
    } else if (mode === "queued" && p) {
      body = `<div class="ok-banner"><div class="giant-ok">RECORDED</div>waiting for sync</div>
        <div class="card">${slipCard(p.slip)}</div>
        <button class="btn" id="nextBtn">SCAN NEXT</button>`;
    } else if (mode === "other_device" && p) {
      body = `<div class="ok-banner">This slip was already dispatched (recorded on another device). No action needed.</div>
        <div class="card">${slipCard(p.slip)}</div>
        <button class="btn" id="nextBtn">SCAN NEXT</button>`;
    } else {
      body = `<div class="err-banner">${esc(state.scan.error || "Invalid QR")}</div>
        <button class="btn" id="nextBtn">Try again</button>`;
    }
    navOn("scan");
    root.innerHTML = top("Scan", { back: false, right: chromeIcons({ search: false }) }) + `<main class="page">${body}</main>`;
    const fetchBtn = document.getElementById("fetchBtn");
    const slipIn = document.getElementById("slipIn");
    if (fetchBtn && slipIn) {
      bindSearchBar(slipIn);
      fetchBtn.onclick = () => lookupSlip(slipIn.value);
      slipIn.addEventListener("keydown", (e) => { if (e.key === "Enter") lookupSlip(slipIn.value); });
    }
    const confirmBtn = document.getElementById("confirmBtn");
    if (confirmBtn) confirmBtn.onclick = confirmSlip;
    const nextBtn = document.getElementById("nextBtn");
    if (nextBtn) nextBtn.onclick = resetScan;
  }
  let chartLoad = null;
  function loadChart() {
    if (window.Chart) return Promise.resolve();
    if (!chartLoad) {
      chartLoad = new Promise(function (resolve, reject) {
        const s = document.createElement("script");
        s.src = cfg.chart;
        s.onload = resolve;
        s.onerror = function (e) { chartLoad = null; reject(e); };
        document.head.appendChild(s);
      });
    }
    return chartLoad;
  }
  let scannerLoad = null;
  function loadScanner() {
    if (window.KnoveraScanner) return Promise.resolve(window.KnoveraScanner);
    if (!scannerLoad) {
      scannerLoad = new Promise(function (resolve, reject) {
        const s = document.createElement("script");
        s.src = "/static/core/mobile/scanner/host.js";
        s.onload = function () { resolve(window.KnoveraScanner); };
        s.onerror = reject;
        document.head.appendChild(s);
      });
    }
    return scannerLoad;
  }
  function setScanHint(msg) {
    const el = document.getElementById("scanHint");
    if (el) el.textContent = msg;
  }
  async function startCamera() {
    const video = document.getElementById("scanVideo");
    if (!video) return;
    try {
      await loadScanner();
    } catch (e) {}
    try {
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { exact: "environment" } }, audio: false });
      } catch (e) {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
      }
      state.scan.stream = stream;
      video.srcObject = stream;
      await video.play();
    } catch (e) {
      const denied = e && (e.name === "NotAllowedError" || e.name === "PermissionDeniedError");
      setScanHint(denied
        ? "Camera permission denied. Allow camera, or type the slip no."
        : "Camera unavailable. Type the slip no.");
      return;
    }
    const torchBtn = document.getElementById("torchBtn");
    if (torchBtn && window.KnoveraScanner && window.KnoveraScanner.canTorch(video)) {
      torchBtn.hidden = false;
      torchBtn.textContent = "Torch";
      torchBtn.onclick = async () => {
        const next = !state.scan.torch;
        const ok = await window.KnoveraScanner.setTorch(video, next);
        if (!ok) return;
        state.scan.torch = next;
        torchBtn.textContent = next ? "Torch off" : "Torch";
      };
    }
    if (!window.KnoveraScanner || !window.KnoveraScanner.createLoop) return;
    state.scan.loop = window.KnoveraScanner.createLoop(video, {
      onHit: function (r) { if (r && r.text) lookupSlip(r.text, r.engine || ""); },
      onMiss: function () { setScanHint("QR not detected"); },
      onHint: function (k) {
        if (k === "low-light") setScanHint("Low light — try the torch");
      },
    });
  }
  async function renderScanDebug() {
    stopCamera();
    navOn("more");
    if (!can("users")) {
      root.innerHTML = top("Scan diagnostics", { fallback: "/more" }) + `<main class="page">${empty("No access")}</main>`;
      return;
    }
    const off = window.KnoveraGateOffline;
    const sc = window.KnoveraScanner || {};
    let pending = [];
    try { pending = off && off.pendingEvents ? await off.pendingEvents() : []; } catch (e) { pending = []; }
    const rows = [
      ["Decoder", state.scan.decoder || "—"],
      ["Network", state.net || "—"],
      ["Health", off && off.isReachable && off.isReachable() ? "reachable" : "down"],
      ["Session", off && off.sessionAlive && off.sessionAlive() ? "ok" : "dead"],
      ["Device", off && off.deviceId ? off.deviceId() : "—"],
      ["Queue", String(pending.length)],
      ["FPS_MS", sc.FPS_MS != null ? String(sc.FPS_MS) : "—"],
      ["CACHE_MS", off && off.CACHE_MS != null ? String(off.CACHE_MS) : "—"],
      ["BACKOFF", off && off.BACKOFF_MS ? off.BACKOFF_MS.join("/") : "—"],
    ];
    const events = pending.map((ev) =>
      `<div class="kv"><span class="k">${esc(ev.status)} · ${esc(String(ev.qrToken || "").slice(0, 8))}</span><span class="v">${esc(String(ev.syncAttempts || 0))} tries</span></div>`
    ).join("");
    root.innerHTML = `${top("Scan diagnostics", { fallback: "/more" })}
    <main class="page">
      <div class="card">${rows.map((r) => `<div class="kv"><span class="k">${esc(r[0])}</span><span class="v">${esc(r[1])}</span></div>`).join("")}</div>
      <div class="sec">Queue</div>
      <div class="card">${events || empty("No pending scans")}</div>
    </main>`;
  }

  async function renderScan() {
    if (document.getElementById("scanVideo") && state.scan.mode === "idle" && state.scan.stream) return;
    stopCamera();
    state.scan.mode = "idle";
    state.scan.pending = null;
    paintScan();
    startCamera();
  }

  /* ───── STOCK ───── */
  async function renderStock(id) {
    navOn("stock");
    if (id) {
      root.innerHTML = top("Stock", { fallback: "/stock" }) + skel();
      let d;
      try { d = await api("/api/mobile/stock/" + id + "/"); }
      catch (e) { root.innerHTML = top("Stock") + `<main class="page">${failBox(e)}</main>`; bindRetry(() => renderStock(id)); return; }
      const t = d.today || {};
      root.innerHTML = `${top(d.name, { fallback: "/stock", right: chromeIcons({ bell: false }) })}
      <main class="page">
        <div class="muted">${esc(d.code)}</div>
        ${chipStatus(d.status)}
        <div class="card">
          <div class="kv"><span class="k">On hand</span><span class="v num">${esc(d.qty)} ${esc(d.unit)}</span></div>
          <div class="kv"><span class="k">Reserved</span><span class="v">${esc(d.reserved || "0")}</span></div>
          <div class="kv"><span class="k">Available</span><span class="v">${esc(d.available || d.qty)}</span></div>
          <div class="kv"><span class="k">Avg cost</span><span class="v">${esc(d.avg_cost || "—")}</span></div>
          <div class="kv"><span class="k">Sale rate</span><span class="v">${esc(d.sale_rate || "—")}</span></div>
          <div class="kv"><span class="k">GST / HSN</span><span class="v">${esc(d.gst || "0")}% · ${esc(d.hsn || "—")}</span></div>
        </div>
        <div class="sec">Today</div>
        <div class="card">
          ${["received","consumed","produced","dispatched","returned","wastage"].map((k) =>
            `<div class="kv"><span class="k">${k}</span><span class="v">${esc(t[k] || "0")}</span></div>`).join("")}
        </div>
        <div class="sec">Recent movement</div>
        <div class="card">${(d.recent || []).map((r) => `<div class="kv"><span class="k">${esc(r.at)} · ${esc(r.reason)}</span><span class="v">${esc(r.qty)}</span></div>`).join("") || empty("No movement")}</div>
        <div class="stack-actions">
          ${can("products") ? `<a class="btn secondary" href="#/products/${d.id}">Open product</a>` : ""}
          ${can("bookings") ? `<a class="btn ghost" href="#/bookings/new">Book order</a>` : ""}
        </div>
      </main>`;
      return;
    }
    const f = qs().filter || "all";
    const q = qs().q || "";
    function cards(rows) {
      return (rows || []).map((r) => `<a class="card" href="#/stock/${r.id}" style="display:block">
        <div style="display:flex;justify-content:space-between;gap:8px"><div class="h3">${esc(r.name)}</div>${chipStatus(r.status)}</div>
        <div class="meta">${esc(r.code)}</div>
        <div class="kv"><span class="k">On hand</span><span class="v num">${esc(r.qty)} ${esc(r.unit)}</span></div>
        <div class="kv"><span class="k">Reserved / avail</span><span class="v">${esc(r.reserved || "0")} / ${esc(r.available || r.qty)}</span></div>
        <div class="kv"><span class="k">Value</span><span class="v">${esc(r.value)}</span></div>
      </a>`).join("") || empty("No records found");
    }
    function listHtml(d) {
      return `<div class="sec">Raw material</div>${cards(d.raw)}
      <div class="sec">Finished goods</div>${cards(d.finished)}`;
    }
    const listSkel = `<div class="sk h"></div><div class="sk"></div><div class="sk"></div><div class="sk h"></div>`;
    root.innerHTML = `${top("Stock", { back: false, right: chromeIcons({ bell: false }) })}
    <main class="page">
      ${searchBarHtml({ id: "stockQ", placeholder: "Search stock", value: q })}
      ${filters([["all","All"],["low","Low stock"]], f)}
      <div id="stockList">${listSkel}</div>
    </main>`;
    const list = document.getElementById("stockList");
    let t = 0, seq = 0;
    function filterVal() {
      const on = root.querySelector("[data-filter].on");
      return (on && on.getAttribute("data-filter")) || "all";
    }
    function qVal() { return (document.getElementById("stockQ") || {}).value || ""; }
    function syncHash() {
      go(withQuery("/stock", { filter: filterVal(), q: qVal() }), { skipRender: true });
    }
    async function loadList() {
      const n = ++seq;
      const fv = filterVal();
      const qv = qVal();
      list.innerHTML = listSkel;
      try {
        const params = [];
        if (fv === "low") params.push("filter=low");
        if (qv) params.push("q=" + encodeURIComponent(qv));
        const d = await api("/api/mobile/stock/" + (params.length ? "?" + params.join("&") : ""));
        if (n !== seq) return;
        list.innerHTML = listHtml(d);
      } catch (e) {
        if (n !== seq) return;
        list.innerHTML = failBox(e);
        bindRetry(loadList);
      }
    }
    bindPills((v) => {
      root.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("on", b.getAttribute("data-filter") === v));
      syncHash();
      loadList();
    });
    bindSearchBar(document.getElementById("stockQ"), () => {
      clearTimeout(t);
      t = setTimeout(() => { syncHash(); loadList(); }, 220);
    });
    await loadList();
  }

  /* ───── DISPATCH ───── */
  async function renderDispatches() {
    navOn("dispatch");
    const f = qs().filter || "all";
    const q = qs().q || "";
    const right = can("dispatch") ? iconPlus("/dispatch/new") : "";
    const listSkel = `<div class="sk h"></div><div class="sk"></div><div class="sk"></div><div class="sk h"></div>`;
    function cards(rows) {
      return (rows || []).map((x) => `<a class="card" href="#/dispatch/${x.id}" style="display:block">
        <div style="display:flex;justify-content:space-between"><div class="num">${esc(x.slip_no)}</div>${chipStatus(x.status)}</div>
        <div class="h3" style="margin-top:6px">${esc(x.party)}</div>
        <div class="kv"><span class="k">${esc(x.vehicle)} · ${esc(x.time)}</span><span class="v">${esc(x.quantity)}</span></div>
      </a>`).join("") || empty("No slips");
    }
    root.innerHTML = `${top("Dispatches", { back: false, right })}
    <main class="page">
      ${can("scan") ? `<a class="btn" href="#/scan">SCAN DISPATCH</a>` : ""}
      ${searchBarHtml({ id: "dispQ", placeholder: "Search slips", value: q })}
      ${filters([["all","All"],["today","Today"],["pending","Pending gate"],["unbilled","Unbilled"]], f)}
      <div id="dispList">${listSkel}</div>
    </main>`;
    const list = document.getElementById("dispList");
    let t = 0, seq = 0;
    function filterVal() {
      const on = root.querySelector("[data-filter].on");
      return (on && on.getAttribute("data-filter")) || "all";
    }
    function qVal() { return (document.getElementById("dispQ") || {}).value || ""; }
    function syncHash() {
      go(withQuery("/dispatches", { filter: filterVal(), q: qVal() }), { skipRender: true });
    }
    async function loadList() {
      const n = ++seq;
      const fv = filterVal();
      const qv = qVal();
      list.innerHTML = listSkel;
      try {
        const d = await api("/api/mobile/dispatches/?filter=" + encodeURIComponent(fv) + (qv ? "&q=" + encodeURIComponent(qv) : ""));
        if (n !== seq) return;
        list.innerHTML = cards(d.dispatches);
      } catch (e) {
        if (n !== seq) return;
        list.innerHTML = failBox(e);
        bindRetry(loadList);
      }
    }
    bindPills((v) => {
      root.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("on", b.getAttribute("data-filter") === v));
      syncHash();
      loadList();
    });
    bindSearchBar(document.getElementById("dispQ"), () => {
      clearTimeout(t);
      t = setTimeout(() => { syncHash(); loadList(); }, 220);
    });
    await loadList();
  }
  async function renderDispatch(id) {
    navOn("dispatch");
    if (id === "new") return renderDispatchNew();
    root.innerHTML = top("Dispatch", { fallback: "/dispatches" }) + skel();
    let d;
    try { d = await api("/api/mobile/dispatch/" + id + "/"); }
    catch (e) { root.innerHTML = top("Dispatch") + `<main class="page">${failBox(e)}</main>`; bindRetry(() => renderDispatch(id)); return; }
    root.innerHTML = `${top(d.slip_no, { fallback: "/dispatches", right: iconShare("shareQr") })}
    <main class="page">
      <div class="card">${slipCard(d, "", { showCode: true })}${impactHtml(d)}
        <div class="kv"><span class="k">Gate</span><span class="v">${chipStatus(d.mobile_status || d.status_display)}</span></div>
        <div class="kv"><span class="k">Billing</span><span class="v">${esc(d.billing || (d.is_billed ? "Billed" : "Unbilled"))}${d.bill_no ? " · " + esc(d.bill_no) : ""}</span></div>
        <div class="kv"><span class="k">Transport</span><span class="v">${esc(d.transport || "—")}</span></div>
      </div>
      <div class="stack-actions">
        ${d.party_id && can("customers") ? `<a class="btn secondary" href="#/customers/${d.party_id}">Customer</a>` : ""}
        ${can("dispatch") && !d.is_billed && d.can_dispatch ? `<button class="btn danger" id="cancelDisp">Cancel</button>` : ""}
      </div>
    </main>`;
    const showQr = document.getElementById("showQr");
    if (showQr) showQr.onclick = () => openQrSheet(d);
    const shareQr = document.getElementById("shareQr");
    if (shareQr) shareQr.onclick = () => shareDispatchQr(d);
    const cd = document.getElementById("cancelDisp");
    if (cd) cd.onclick = async () => {
      if (!confirm("Cancel this dispatch?")) return;
      try { await api("/api/mobile/dispatch/" + id + "/cancel/", { method: "POST", body: {} }); toast("Cancelled"); go("/dispatches", { replace: true }); }
      catch (e) { toast(e.message); }
    };
  }
  async function renderDispatchNew() {
    if (!can("dispatch")) {
      root.innerHTML = top("New dispatch", { fallback: "/dispatches" }) + `<main class="page">${empty("You don't have access to that.")}</main>`;
      return;
    }
    const q = qs();
    root.innerHTML = top("New dispatch", { fallback: "/dispatches" }) + `<main class="page">
      <div class="field"><label>Customer *</label>${pickHtml({ id: "pickParty", placeholder: "Select customer" })}</div>
      <input type="hidden" id="partyId" value="${esc(q.customer || q.party || "")}">
      <div class="field"><label>Vehicle</label><input id="veh"></div>
      <div class="field"><label>Transporter</label><input id="tr"></div>
      <div class="sec">Lines</div><div id="lines"></div>
      <button class="btn secondary" id="addLine">Add product</button>
      ${sticky("Save dispatch", "saveDisp")}
    </main>`;
    const lines = [];
    const pickBtn = document.getElementById("pickParty");
    if (q.booking) {
      try {
        const b = await api("/api/mobile/booking/" + q.booking + "/");
        document.getElementById("partyId").value = b.party_id;
        setPick(pickBtn, { name: b.party, code: b.party_code || "" }, "Select customer");
        (b.lines || []).forEach((ln) => {
          if (parseFloat(ln.remaining || ln.qty) > 0) {
            lines.push(productLine(ln, { qty: ln.remaining || ln.qty }));
          }
        });
      } catch (e) { toast(e.message); }
    } else if (q.customer || q.party) {
      try {
        const p = await api("/api/mobile/party/" + (q.customer || q.party) + "/");
        document.getElementById("partyId").value = p.id;
        setPick(pickBtn, { name: p.name, code: p.code }, "Select customer");
      } catch (e) {}
    }
    function paintLines() {
      document.getElementById("lines").innerHTML = lineCardsHtml(lines, ["qty"]);
      bindLineCards(lines, paintLines);
    }
    paintLines();
    pickBtn.onclick = function () {
      pickParty("customers", (p) => {
        document.getElementById("partyId").value = p.id;
        setPick(pickBtn, p, "Select customer");
      }, pickBtn);
    };
    document.getElementById("addLine").onclick = function () {
      pickProduct((p) => { lines.push(productLine(p)); paintLines(); }, this);
    };
    document.getElementById("saveDisp").onclick = () => confirmLines(lines, { onOk: postDisp });
    async function postDisp() {
      const btn = document.getElementById("saveDisp");
      if (!btn || btn.disabled) return;
      btn.disabled = true; btn.textContent = "Saving…";
      try {
        const body = {
          party_id: document.getElementById("partyId").value,
          vehicle: document.getElementById("veh").value,
          transport: document.getElementById("tr").value,
          lines: lines,
          booking_id: q.booking || "",
        };
        const res = await api("/api/mobile/dispatch/", { method: "POST", body: body });
        toast("Dispatch " + res.slip_no + " saved");
        go("/dispatch/" + res.id, { replace: true });
      } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save dispatch"; }
    }
  }

  /* ───── MORE ───── */
  function renderMore() {
    navOn("more");
    const b = state.boot || {};
    const n = b.nav || {};
    const sections = [
      ["Sales & parties", [
        n.customers && ["/customers", "Customers"],
        n.suppliers && ["/suppliers", "Suppliers"],
        n.bills && ["/sales", "Sales / invoices"],
        n.receipts && ["/receipts", "Receipts"],
        n.bookings && ["/bookings", "Bookings"],
      ].filter(Boolean)],
      ["Inventory", [
        n.products && ["/products", "Products"],
        n.stock && ["/stock", "Stock"],
        (n.production || n.stock) && ["/materials", "Materials"],
        n.production && ["/production", "Production"],
        n.dispatches && ["/dispatches", "Dispatches"],
        n.purchases && ["/purchases", "Purchases"],
        n.payments && ["/payments", "Payments"],
      ].filter(Boolean)],
      ["Finance", [
        n.expenses && ["/expenses", "Expenses & payroll"],
        n.analytics && ["/analytics", "Analytics"],
        n.reports && ["/reports", "Reports"],
      ].filter(Boolean)],
      ["Settings", [
        n.notifications && ["/notifications", "Notifications"],
        n.notifications && ["/settings/notifications", "Notification settings"],
        ["/security", "My security"],
        n.company && ["/settings/company", "Company"],
        n.users && ["/settings/users", "Users"],
        n.users && ["/scan/debug", "Scan diagnostics"],
        n.devices && ["/settings/devices", "Devices"],
        n.einvoice && ["/utility/einvoice", "Bulk e-invoice JSON"],
      ].filter(Boolean)],
    ];
    const desk = [];
    if (can("bill_formats")) desk.push(["/settings/pdf-formats/", "Bill PDF designer"]);
    if (can("categories")) desk.push(["/categories/", can("rate_sheets") ? "Rate sheet / categories" : "Product categories"]);
    root.innerHTML = `${top("More", { back: false, right: chromeIcons({ search: false }) })}
    <main class="page">
      <div class="card"><div class="h3">${esc((b.user && b.user.name) || "")}</div>
        <div class="muted">${esc(b.company || "")}${b.user && b.user.is_owner ? " · Owner" : ""}</div></div>
      ${n.search ? `<a class="more-link" href="#/search"><span>Search</span><span class="arrow">›</span></a>` : ""}
      ${sections.map(([title, items]) => items.length ? `<div class="sec">${esc(title)}</div>
        <div class="card" style="padding:4px 14px">${items.map(([href, label]) =>
          `<a class="more-link" href="#${href}"><span>${esc(label)}</span><span class="arrow">›</span></a>`).join("")}</div>` : "").join("")}
      ${desk.length ? `<div class="sec">Desktop tools</div><div class="card" style="padding:4px 14px">${desk.map(([href, label]) =>
        `<a class="more-link" href="${esc(href)}"><span>${esc(label)}</span><span class="arrow">›</span></a>`).join("")}</div>` : ""}
      ${deskCard("Open the full desktop app")}
      <form method="post" action="${cfg.logout}"><input type="hidden" name="csrfmiddlewaretoken" value="${csrf()}">
        <button class="btn secondary" type="submit">Sign Out</button></form>
    </main>`;
  }

  /* ───── PARTIES ───── */
  async function renderPartyList(type) {
    navOn("more");
    const f = qs().filter || "all";
    const title = type === "customers" ? "Customers" : "Suppliers";
    const canEdit = type === "customers" ? can("customers") : can("suppliers");
    root.innerHTML = top(title, { fallback: "/more", right: canEdit ? iconPlus("/" + type + "/new") : "" }) + skel();
    let page = 1, rows = [];
    async function load(reset) {
      const qval = (document.getElementById("partyQ") || {}).value || qs().q || "";
      const keep = document.activeElement && document.activeElement.id === "partyQ";
      const d = await api("/api/mobile/parties/?type=" + (type === "customers" ? "customer" : "supplier") + "&filter=" + encodeURIComponent(f) + "&page=" + page + "&q=" + encodeURIComponent(qval));
      if (reset) rows = d.parties || []; else rows = rows.concat(d.parties || []);
      paint(d, qval, keep);
    }
    function paint(d, qval, keep) {
      root.innerHTML = `${top(title, { fallback: "/more", right: canEdit ? iconPlus("/" + type + "/new") : "" })}
      <main class="page">
        ${searchBarHtml({ id: "partyQ", placeholder: "Search " + title.toLowerCase(), value: qval || "" })}
        ${filters([["all","All"],["outstanding","Outstanding"],["active","Active"],["inactive","Inactive"]], f)}
        ${rows.map((p) => `<div class="card">
          <div class="h3">${esc(p.name)}</div>
          <div class="meta">${esc(p.code)} · ${esc(p.city)}</div>
          <div class="kv"><span class="k">Balance</span><span class="v num ${p.side === "Dr" ? "amt-dr" : p.side === "Cr" ? "amt-cr" : ""}">${esc(p.balance)} ${esc(p.side)}</span></div>
          <div class="kv"><span class="k">Phone</span><span class="v">${esc(p.phone || "—")}</span></div>
          <div class="stack-actions">
            <a class="btn secondary" href="#/${type}/${p.id}">View</a>
            <a class="btn ghost" href="#/${type}/${p.id}/ledger">Ledger</a>
            ${canEdit ? `<a class="btn ghost" href="#/${type}/${p.id}/edit">Edit</a>` : ""}
          </div>
        </div>`).join("") || empty("No records found")}
        ${loadMore(d)}
      </main>`;
      bindPills((v) => go(withQuery("/" + type, { filter: v, q: (document.getElementById("partyQ") || {}).value || "" })));
      let t = 0;
      bindSearchBar(document.getElementById("partyQ"), () => { clearTimeout(t); t = setTimeout(() => { page = 1; load(true); }, 220); });
      refocusSearch("partyQ", keep);
      const mb = document.getElementById("moreBtn");
      if (mb) mb.onclick = () => { page += 1; load(false); };
    }
    try { await load(true); }
    catch (e) { root.innerHTML = top(title) + `<main class="page">${failBox(e)}</main>`; bindRetry(() => renderPartyList(type)); }
  }
  async function renderPartyDetail(type, id, mode) {
    navOn("more");
    if (id === "new" || mode === "edit") return renderPartyForm(type, id === "new" ? null : id);
    if (mode === "ledger") return renderPartyLedger(type, id);
    root.innerHTML = top(type === "customers" ? "Customer" : "Supplier", { fallback: "/" + type }) + skel();
    let d;
    try { d = await api("/api/mobile/party/" + id + "/"); }
    catch (e) { root.innerHTML = top("Party") + `<main class="page">${failBox(e)}</main>`; bindRetry(() => renderPartyDetail(type, id)); return; }
    const isCust = d.is_customer;
    const billHref = isCust ? "/sales/new/choice?customer=" + id : "/purchases/new?supplier=" + id;
    root.innerHTML = `${top(d.name, { fallback: "/" + type })}
    <main class="page">
      <div class="muted">${esc(d.code)} · ${esc(d.city)}</div>
      <div class="card">
        <div class="kv"><span class="k">Balance</span><span class="v num ${d.side === "Dr" ? "amt-dr" : "amt-cr"}">${esc(d.balance)} ${esc(d.side)}</span></div>
        <div class="kv"><span class="k">Phone</span><span class="v">${esc(d.phone || "—")}</span></div>
        <div class="kv"><span class="k">GSTIN</span><span class="v">${esc(d.gstin || "—")}</span></div>
        <div class="kv"><span class="k">Credit days</span><span class="v">${esc(d.credit_days || 0)}</span></div>
        <div class="kv"><span class="k">Credit limit</span><span class="v">${esc(d.credit_limit || "—")}</span></div>
      </div>
      <div class="stack-actions">
        ${(isCust ? can("bills") : can("purchases")) ? `<a class="btn" href="#${billHref}">New ${isCust ? "Bill" : "Purchase"}</a>` : ""}
        <a class="btn secondary" href="#/${type}/${id}/ledger">Ledger</a>
        ${isCust && (can("bills") || can("report.sales")) ? `<a class="btn ghost" href="#/sales?customer=${id}">Bills</a>` : ""}
        ${!isCust && (can("purchases") || can("report.purchase")) ? `<a class="btn ghost" href="#/purchases?supplier=${id}">Purchases</a>` : ""}
        ${(isCust ? can("customers") : can("suppliers")) ? `<a class="btn ghost" href="#/${type}/${id}/edit">Edit</a>` : ""}
      </div>
    </main>`;
  }
  async function renderPartyLedger(type, id) {
    root.innerHTML = top("Ledger", { fallback: "/" + type + "/" + id }) + skel();
    let d;
    try { d = await api("/api/mobile/party/" + id + "/ledger/"); }
    catch (e) { root.innerHTML = top("Ledger") + `<main class="page">${failBox(e)}</main>`; return; }
    root.innerHTML = `${top("Ledger", { fallback: "/" + type + "/" + id })}
    <main class="page">${(d.rows || []).map((r) => `<a class="report-row" href="${r.route ? "#" + r.route : "#"}">
      <div class="muted">${esc(r.date)}</div>
      <div class="h3">${esc(r.particular)}</div>
      <div class="kv"><span class="k">${r.debit ? "Dr " + r.debit : ""} ${r.credit ? "Cr " + r.credit : ""}</span>
        <span class="v">${esc(r.balance)} ${esc(r.side)}</span></div>
    </a>`).join("") || empty("No records found")}</main>`;
  }
  async function renderPartyForm(type, id) {
    let d = { is_active: true };
    if (id) {
      try { d = await api("/api/mobile/party/" + id + "/"); }
      catch (e) { root.innerHTML = top("Edit") + `<main class="page">${failBox(e)}</main>`; return; }
    }
    root.innerHTML = `${top(id ? "Edit" : "New " + (type === "customers" ? "customer" : "supplier"), { fallback: id ? "/" + type + "/" + id : "/" + type })}
    <main class="page">
      <details class="acc" open><summary>Basic</summary><div class="acc-body">
        <div class="field"><label>Name *</label><input id="name" value="${esc(d.name || "")}"></div>
        <div class="row2"><div class="field"><label>Phone</label><input id="phone" value="${esc(d.phone || "")}"></div>
          <div class="field"><label>Mobile</label><input id="mobile" value="${esc(d.mobile || "")}"></div></div>
        <div class="field"><label>City</label><input id="city" value="${esc(d.city || "")}"></div>
      </div></details>
      <details class="acc"><summary>Tax</summary><div class="acc-body">
        <div class="field"><label>GSTIN</label><input id="gstin" value="${esc(d.gstin || "")}"></div>
        <div class="field"><label>PAN</label><input id="pan" value="${esc(d.pan_no || "")}"></div>
        <div class="field"><label>State code</label><input id="state_code" value="${esc(d.state_code || "")}"></div>
      </div></details>
      <details class="acc"><summary>Address</summary><div class="acc-body">
        <div class="field"><label>Line 1</label><input id="a1" value="${esc(d.address_line1 || "")}"></div>
        <div class="field"><label>Line 2</label><input id="a2" value="${esc(d.address_line2 || "")}"></div>
        <div class="field"><label>Line 3</label><input id="a3" value="${esc(d.address_line3 || "")}"></div>
      </div></details>
      <details class="acc"><summary>Financial</summary><div class="acc-body">
        <div class="row2"><div class="field"><label>Credit days</label><input id="cdays" type="number" value="${esc(d.credit_days || 0)}"></div>
          <div class="field"><label>Credit limit</label><input id="clim" value="${esc(d.credit_limit_raw || 0)}"></div></div>
      </div></details>
      ${sticky("Save", "saveParty")}
    </main>`;
    document.getElementById("saveParty").onclick = async () => {
      const btn = document.getElementById("saveParty");
      if (btn.disabled) return;
      btn.disabled = true; btn.textContent = "Saving…";
      const body = {
        type: type === "customers" ? "customer" : "supplier",
        name: document.getElementById("name").value,
        phone: document.getElementById("phone").value,
        mobile: document.getElementById("mobile").value,
        city: document.getElementById("city").value,
        gstin: document.getElementById("gstin").value,
        pan_no: document.getElementById("pan").value,
        state_code: document.getElementById("state_code").value,
        address_line1: document.getElementById("a1").value,
        address_line2: document.getElementById("a2").value,
        address_line3: document.getElementById("a3").value,
        credit_days: document.getElementById("cdays").value,
        credit_limit: document.getElementById("clim").value,
      };
      try {
        const url = id ? "/api/mobile/party/" + id + "/save/" : "/api/mobile/parties/";
        const res = await api(url, { method: "POST", body: body });
        toast("Saved");
        go("/" + type + "/" + res.id, { replace: true });
      } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save"; }
    };
  }

  /* ───── PRODUCTS ───── */
  async function renderProducts(id, mode) {
    navOn("more");
    if (id === "new" || mode === "edit") return renderProductForm(id === "new" ? null : id);
    if (id) {
      root.innerHTML = top("Product", { fallback: "/products" }) + skel();
      let d;
      try { d = await api("/api/mobile/product/" + id + "/"); }
      catch (e) { root.innerHTML = top("Product") + `<main class="page">${failBox(e)}</main>`; return; }
      root.innerHTML = `${top(d.name, { fallback: "/products", right: can("products") ? `<a class="icon-btn" href="#/products/${id}/edit" aria-label="Edit">${svg('<path d="M4 20h4l10-10-4-4L4 16v4zM14 6l4 4"/>')}</a>` : "" })}
      <main class="page">
        <div class="muted">${esc(d.code)}</div>
        <div class="card">
          <div class="kv"><span class="k">Category</span><span class="v">${esc(d.category || "—")}</span></div>
          <div class="kv"><span class="k">Unit</span><span class="v">${esc(d.unit)}</span></div>
          <div class="kv"><span class="k">GST / HSN</span><span class="v">${esc(d.gst)}% · ${esc(d.hsn || "—")}</span></div>
          <div class="kv"><span class="k">Sale price</span><span class="v">${esc(d.sale_rate)}</span></div>
          <div class="kv"><span class="k">Avg cost</span><span class="v">${esc(d.avg_cost)}</span></div>
          <div class="kv"><span class="k">On hand</span><span class="v">${esc(d.qty)}</span></div>
          <div class="kv"><span class="k">Reserved</span><span class="v">${esc(d.reserved)}</span></div>
          <div class="kv"><span class="k">Available</span><span class="v">${esc(d.available)}</span></div>
        </div>
        <div class="sec">BOM</div>
        <div class="card">${(d.bom || []).map((b) => `<div class="kv"><span class="k">${esc(b.name)}</span><span class="v">${esc(b.qty_per_unit)} ${esc(b.unit)}</span></div>`).join("") || empty("No BOM")}</div>
        <div class="sec">Price history</div>
        <div class="card">${(d.prices || []).map((p) => `<div class="kv"><span class="k">${esc(p.date)}</span><span class="v">${esc(p.rate)}</span></div>`).join("") || empty("No history")}</div>
        <div class="stack-actions">
          <a class="btn secondary" href="#/stock/${d.id}">Stock detail</a>
          ${can("products") ? `<a class="btn" href="#/products/${id}/edit">Edit</a>` : ""}
        </div>
      </main>`;
      return;
    }
    root.innerHTML = top("Products", { fallback: "/more", right: can("products") ? iconPlus("/products/new") : "" }) + skel();
    let page = 1, rows = [];
    async function load(reset) {
      const q = (document.getElementById("prodQ") || {}).value || "";
      const keep = document.activeElement && document.activeElement.id === "prodQ";
      const d = await api("/api/mobile/products/?page=" + page + "&q=" + encodeURIComponent(q));
      if (reset) rows = d.products || []; else rows = rows.concat(d.products || []);
      root.innerHTML = `${top("Products", { fallback: "/more", right: can("products") ? iconPlus("/products/new") : "" })}
      <main class="page">
        ${searchBarHtml({ id: "prodQ", placeholder: "Search products", value: q })}
        ${rows.map((p) => `<a class="card" href="#/products/${p.id}" style="display:block">
          <div class="h3">${esc(p.name)}</div>
          <div class="meta">${esc(p.code)} · ${esc(p.category)}</div>
          <div class="kv"><span class="k">${esc(p.qty)} ${esc(p.unit)}</span><span class="v">${esc(p.sale_rate)}</span></div>
        </a>`).join("") || empty("No records found")}
        ${loadMore(d)}
      </main>`;
      let t = 0;
      bindSearchBar(document.getElementById("prodQ"), () => { clearTimeout(t); t = setTimeout(() => { page = 1; load(true); }, 220); });
      refocusSearch("prodQ", keep);
      const mb = document.getElementById("moreBtn");
      if (mb) mb.onclick = () => { page += 1; load(false); };
    }
    try { await load(true); }
    catch (e) { root.innerHTML = top("Products") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderProductForm(id) {
    let d = {};
    if (id) {
      try { d = await api("/api/mobile/product/" + id + "/"); }
      catch (e) { root.innerHTML = top("Product") + `<main class="page">${failBox(e)}</main>`; return; }
    }
    const units = await api("/api/mobile/lookups/?kind=units").catch(() => ({ items: [] }));
    const cats = await api("/api/mobile/lookups/?kind=categories").catch(() => ({ items: [] }));
    root.innerHTML = `${top(id ? "Edit product" : "New product", { fallback: id ? "/products/" + id : "/products" })}
    <main class="page">
      <div class="field"><label>Name *</label><input id="name" value="${esc(d.name || "")}"></div>
      <div class="field"><label>Unit</label><select id="unit">${(units.items || []).map((u) => `<option value="${u.id}" ${String(u.id) === String(d.unit_id) ? "selected" : ""}>${esc(u.code)}</option>`).join("")}</select></div>
      <div class="field"><label>Category</label><select id="cat"><option value="">—</option>${(cats.items || []).map((c) => `<option value="${c.id}" ${String(c.id) === String(d.category_id) ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></div>
      <div class="row2"><div class="field"><label>GST %</label><input id="gst" value="${esc(d.gst || 0)}"></div>
        <div class="field"><label>HSN</label><input id="hsn" value="${esc(d.hsn || "")}"></div></div>
      <div class="field"><label>Sale price</label><input id="rate" value="${esc(d.sale_rate_raw || 0)}"></div>
      ${sticky("Save", "saveProd")}
    </main>`;
    document.getElementById("saveProd").onclick = async () => {
      const btn = document.getElementById("saveProd");
      if (btn.disabled) return;
      btn.disabled = true; btn.textContent = "Saving…";
      const body = {
        name: document.getElementById("name").value,
        unit_id: document.getElementById("unit").value,
        category_id: document.getElementById("cat").value,
        gst_percent: document.getElementById("gst").value,
        hsn: document.getElementById("hsn").value,
        sale_rate: document.getElementById("rate").value,
      };
      try {
        const url = id ? "/api/mobile/product/" + id + "/" : "/api/mobile/products/";
        const res = await api(url, { method: "POST", body: body });
        toast("Saved");
        go("/products/" + res.id, { replace: true });
      } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save"; }
    };
  }

  /* ───── SALES ───── */
  async function renderSales(id, mode) {
    navOn("more");
    if (!id) {
      const f = qs().filter || "all";
      const party = qs().customer || qs().party || "";
      root.innerHTML = top("Sales", { fallback: "/more", right: can("bills") ? iconPlus("/sales/new/choice") : "" }) + skel();
      let page = 1, rows = [];
      async function load(reset) {
        const qval = (document.getElementById("billQ") || {}).value || qs().q || "";
        const keep = document.activeElement && document.activeElement.id === "billQ";
        const d = await api("/api/mobile/bills/?filter=" + encodeURIComponent(f) + "&page=" + page + "&q=" + encodeURIComponent(qval) + (party ? "&customer=" + encodeURIComponent(party) : ""));
        if (reset) rows = d.bills || []; else rows = rows.concat(d.bills || []);
        root.innerHTML = `${top("Sales", { fallback: "/more", right: can("bills") ? iconPlus("/sales/new/choice") : "" })}
        <main class="page">
          ${searchBarHtml({ id: "billQ", placeholder: "Search invoices", value: qval })}
          ${filters([["all","All"],["invoice","Invoice"],["credit","Credit"]], f)}
          ${rows.map((b) => `<a class="card" href="#/sales/${b.id}" style="display:block">
            <div style="display:flex;justify-content:space-between"><div class="num">${esc(b.no)}</div>${chipStatus(b.kind)}</div>
            <div class="h3" style="margin-top:6px">${esc(b.party)}</div>
            <div class="kv"><span class="k">${esc(b.date)} · ${esc(b.qty)}</span><span class="v num">${esc(b.total)}</span></div>
          </a>`).join("") || empty("No records found")}
          ${loadMore(d)}
        </main>`;
        bindPills((v) => go(withQuery("/sales", { filter: v, q: (document.getElementById("billQ") || {}).value || "", customer: party })));
        let t = 0;
        bindSearchBar(document.getElementById("billQ"), () => { clearTimeout(t); t = setTimeout(() => { page = 1; load(true); }, 220); });
        refocusSearch("billQ", keep);
        const mb = document.getElementById("moreBtn");
        if (mb) mb.onclick = () => { page += 1; load(false); };
      }
      try { await load(true); } catch (e) { root.innerHTML = top("Sales") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (id === "new" && mode === "choice") return renderSalesChoice();
    if (id === "new" && (mode === "fetch" || (qs().source === "dispatch" && !qs().dispatch))) return renderFetchDispatch();
    if (id === "new") return renderBillForm();
    root.innerHTML = top("Invoice", { fallback: "/sales" }) + skel();
    let d;
    try { d = await api("/api/mobile/bill/" + id + "/"); }
    catch (e) { root.innerHTML = top("Invoice") + `<main class="page">${failBox(e)}</main>`; return; }
    root.innerHTML = `${top(d.no, { fallback: "/sales" })}
    <main class="page">
      ${chipStatus(d.kind_label)}
      <div class="h2" style="margin:8px 0">${esc(d.party)}</div>
      <div class="card">${(d.lines || []).map((ln) => `<div class="kv"><span class="k">${esc(ln.name)} · ${esc(ln.qty)} ${esc(ln.unit)}</span><span class="v">${esc(ln.total)}</span></div>`).join("")}</div>
      <div class="total-bar"><div class="lbl">Grand total</div><div class="amt">${esc(d.grand_total || d.total)}</div></div>
      <div class="stack-actions">
        ${d.party_id ? `<a class="btn secondary" href="#/customers/${d.party_id}">Customer</a>` : ""}
        ${d.dispatch_id ? `<a class="btn ghost" href="#/dispatch/${d.dispatch_id}">Dispatch</a>` : ""}
        <a class="btn ghost" href="${esc(d.print_url)}">Print</a>
      </div>
    </main>`;
  }
  function renderSalesChoice() {
    const cust = qs().customer;
    const cq = cust ? { customer: cust } : {};
    root.innerHTML = `${top("New Sales Invoice", { fallback: "/sales" })}
    <main class="page">
      ${cust ? `<div class="flash">Customer preselected</div>` : ""}
      <p class="muted">Link a challan, or bill with no slip.</p>
      <button class="mode-card" id="linkSlip"><div class="ttl">Link to a dispatch slip</div><div class="muted" style="margin-top:4px">Search a challan, then continue. Number only.</div></button>
      <button class="mode-card" id="blankBill"><div class="ttl">Bill directly</div><div class="muted" style="margin-top:4px">Blank voucher · no challan link</div></button>
      <div class="sec">Other kinds</div>
      <a class="more-link" href="#${withQuery("/sales/new", Object.assign({ kind: "service" }, cq))}"><span>Service Charges Invoice</span><span class="arrow">›</span></a>
      <a class="more-link" href="#${withQuery("/sales/new", Object.assign({ kind: "credit" }, cq))}"><span>Credit Note</span><span class="arrow">›</span></a>
    </main>`;
    document.getElementById("linkSlip").onclick = () => go(withQuery("/sales/new/fetch", cq));
    document.getElementById("blankBill").onclick = () => {
      resetDraft();
      state.draft.source = "blank";
      if (cust) state.draft.partyId = cust;
      go(withQuery("/sales/new", Object.assign({ source: "blank" }, cq)));
    };
  }
  async function renderFetchDispatch() {
    const q = qs();
    root.innerHTML = top("Link dispatch slip", { fallback: "/sales/new/choice" }) + skel();
    let d;
    try { d = await api("/api/mobile/lookups/?kind=unbilled" + (q.customer ? "&party=" + q.customer : "")); }
    catch (e) { root.innerHTML = top("Link dispatch slip") + `<main class="page">${failBox(e)}</main>`; return; }
    const items = d.items || [];
    root.innerHTML = `${top("Link dispatch slip", { fallback: "/sales/new/choice" })}
    <main class="page">
      <p class="muted">Search a challan, then continue the bill. Lines are not copied.</p>
      ${searchBarHtml({ id: "fetchQ", placeholder: "Slip no or party…" })}
      <div id="fetchList"></div>
    </main>`;
    function paintFetch(qval) {
      const term = (qval || "").trim().toLowerCase();
      const rows = !term ? items : items.filter((x) => {
        const blob = ((x.party || "") + " " + (x.slip_no || "")).toLowerCase();
        return term.split(/\s+/).every((t) => blob.indexOf(t) >= 0);
      });
      const box = document.getElementById("fetchList");
      if (!box) return;
      box.innerHTML = rows.map((x) => `<button class="card" style="width:100%;text-align:left" data-fetch="${x.id}" data-party="${x.party_id || ""}">
        <div class="num">${esc(x.slip_no)}</div><div class="h3">${esc(x.party)}</div>
        <div class="meta">${esc(x.quantity)}</div>
      </button>`).join("") || empty(term ? "No matches" : "No unbilled dispatches");
      box.querySelectorAll("[data-fetch]").forEach((b) => {
        b.onclick = () => {
          resetDraft();
          state.draft.source = "blank";
          state.draft.linkSlipId = b.dataset.fetch;
          state.draft.partyId = q.customer || b.dataset.party;
          go(withQuery("/sales/new", { source: "blank", slip: b.dataset.fetch, customer: state.draft.partyId }));
        };
      });
    }
    bindSearchBar(document.getElementById("fetchQ"), (el) => paintFetch(el.value));
    paintFetch("");
  }
  async function renderBillForm() {
    const q = qs();
    if (!state.draft) resetDraft();
    if (q.kind) state.draft.kind = q.kind;
    if (q.customer) state.draft.partyId = q.customer;
    if (q.slip || q.dispatch) state.draft.linkSlipId = q.slip || q.dispatch;
    if (q.source) state.draft.source = q.source;
    if (state.draft.linkSlipId && !state.draft.linkSlipNo) {
      try {
        const d = await api("/api/mobile/dispatch/" + state.draft.linkSlipId + "/");
        state.draft.linkSlipNo = d.slip_no;
        state.draft.partyId = state.draft.partyId || d.party_id;
        state.draft.partyName = state.draft.partyName || d.party;
      } catch (e) { toast(e.message); }
    }
    if (state.draft.partyId && !state.draft.partyName) {
      try { const p = await api("/api/mobile/party/" + state.draft.partyId + "/"); state.draft.partyName = p.name; state.draft.partyCode = p.code; }
      catch (e) {}
    }
    const lines = state.draft.lines;
    function paint() {
      root.innerHTML = `${top("New invoice", { fallback: "/sales/new/choice" })}
      <main class="page">
        <div class="field"><label>Customer *</label>
          ${pickHtml({ id: "pickCust", name: state.draft.partyName, code: state.draft.partyCode, placeholder: "Select customer" })}</div>
        ${state.draft.linkSlipNo ? `<div class="flash">Linked to ${esc(state.draft.linkSlipNo)}. Enter lines here.</div>` : ""}
        <div class="sec">Lines</div>
        <div id="lines">${lineCardsHtml(lines, ["qty", "rate", "disc", "gst"])}</div>
        <button class="btn secondary" id="addLine">Add product</button>
        <div class="field"><label>Salesman</label><input id="sm" value="${esc(state.draft.salesman || "")}"></div>
        ${sticky("Save invoice", "saveBill")}
      </main>`;
      bindLineCards(lines, paint);
      document.getElementById("pickCust").onclick = function () {
        pickParty("customers", (p) => {
          state.draft.partyId = p.id; state.draft.partyName = p.name; state.draft.partyCode = p.code; paint();
        }, this);
      };
      document.getElementById("addLine").onclick = function () {
        pickProduct((p) => {
          lines.push(productLine(p, { rate: p.rate, disc: "0", gst: p.gst }));
          paint();
        }, this);
      };
      document.getElementById("saveBill").onclick = () => confirmLines(lines, { onOk: saveBill });
    }
    async function saveBill() {
      const btn = document.getElementById("saveBill");
      if (btn.disabled) return;
      btn.disabled = true; btn.textContent = "Saving…";
      state.draft.salesman = (document.getElementById("sm") || {}).value || "";
      try {
        const res = await api("/api/mobile/bill/", { method: "POST", body: {
          kind: state.draft.kind || "invoice",
          party_id: state.draft.partyId,
          link_slip: state.draft.linkSlipId || "",
          salesman: state.draft.salesman,
          lines: lines,
        }});
        state.flash = "Invoice " + res.no + " saved";
        toast("Saved " + res.no);
        resetDraft();
        go("/sales/" + res.id, { replace: true });
      } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save invoice"; }
    }
    paint();
  }

  /* ───── PURCHASES ───── */
  async function renderPurchases(id) {
    navOn("more");
    if (!id) {
      const supplier = qs().supplier || qs().party || "";
      root.innerHTML = top("Purchases", { fallback: "/more", right: can("purchases") ? iconPlus("/purchases/new") : "" }) + skel();
      try {
        const d = await api("/api/mobile/purchases/" + (supplier ? "?supplier=" + encodeURIComponent(supplier) : ""));
        root.innerHTML = `${top("Purchases", { fallback: "/more", right: can("purchases") ? iconPlus("/purchases/new") : "" })}
        <main class="page">${(d.purchases || []).map((p) => `<a class="card" href="#/purchases/${p.id}" style="display:block">
          <div class="num">${esc(p.no)}</div><div class="h3">${esc(p.party)}</div>
          <div class="kv"><span class="k">${esc(p.date)}</span><span class="v">${esc(p.total)}</span></div>
        </a>`).join("") || empty("No records found")}</main>`;
      } catch (e) { root.innerHTML = top("Purchases") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (id === "new") return renderPurchaseForm();
    root.innerHTML = top("Purchase", { fallback: "/purchases" }) + skel();
    try {
      const d = await api("/api/mobile/purchase/" + id + "/");
      root.innerHTML = `${top(d.no, { fallback: "/purchases" })}
      <main class="page">
        <div class="h2">${esc(d.party)}</div>
        <div class="card">${(d.lines || []).map((ln) => `<div class="kv"><span class="k">${esc(ln.name)} · ${esc(ln.qty)}</span><span class="v">${esc(ln.total)}</span></div>`).join("")}</div>
        <div class="total-bar"><div class="lbl">Grand total</div><div class="amt">${esc(d.grand_total || d.total)}</div></div>
        ${d.party_id ? `<a class="btn secondary" href="#/suppliers/${d.party_id}">Supplier</a>` : ""}
      </main>`;
    } catch (e) { root.innerHTML = top("Purchase") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderPurchaseForm() {
    const q = qs();
    const draft = { partyId: q.supplier || "", partyName: "", partyCode: "", lines: [] };
    if (draft.partyId) {
      try { const p = await api("/api/mobile/party/" + draft.partyId + "/"); draft.partyName = p.name; draft.partyCode = p.code; } catch (e) {}
    }
    function paint() {
      root.innerHTML = `${top("New purchase", { fallback: "/purchases" })}
      <main class="page">
        <div class="field"><label>Supplier *</label>
          ${pickHtml({ id: "pick", name: draft.partyName, code: draft.partyCode, placeholder: "Select supplier" })}</div>
        <div id="lines">${lineCardsHtml(draft.lines, ["qty", "rate"])}</div>
        <button class="btn secondary" id="addLine">Add product</button>
        ${sticky("Save purchase", "savePur")}
      </main>`;
      bindLineCards(draft.lines, paint);
      document.getElementById("pick").onclick = function () {
        pickParty("suppliers", (p) => { draft.partyId = p.id; draft.partyName = p.name; draft.partyCode = p.code; paint(); }, this);
      };
      document.getElementById("addLine").onclick = function () {
        pickProduct((p) => { draft.lines.push(productLine(p, { rate: p.rate, gst: p.gst })); paint(); }, this);
      };
      document.getElementById("savePur").onclick = () => confirmLines(draft.lines, { onOk: postPur });
      async function postPur() {
        const btn = document.getElementById("savePur");
        if (!btn || btn.disabled) return;
        btn.disabled = true; btn.textContent = "Saving…";
        try {
          const res = await api("/api/mobile/purchase/", { method: "POST", body: { party_id: draft.partyId, lines: draft.lines } });
          toast("Saved " + res.no);
          go("/purchases/" + res.id, { replace: true });
        } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save purchase"; }
      }
    }
    paint();
  }

  /* ───── VOUCHERS / BOOKINGS / PRODUCTION ───── */
  async function renderVoucher(kind, id) {
    const vtype = kind === "payments" ? "payment" : "receipt";
    const title = kind === "payments" ? "Payments" : "Receipts";
    const feat = kind === "payments" ? "payments" : "receipts";
    navOn("more");
    if (!id) {
      root.innerHTML = top(title, { fallback: "/more", right: can(feat) ? iconPlus("/" + kind + "/new") : "" }) + skel();
      try {
        const d = await api("/api/mobile/vouchers/?vtype=" + vtype);
        root.innerHTML = `${top(title, { fallback: "/more", right: can(feat) ? iconPlus("/" + kind + "/new") : "" })}
        <main class="page">${(d.vouchers || []).map((v) => `<a class="card" href="#/${kind}/${v.id}" style="display:block">
          <div class="num">${esc(v.no)}</div><div class="h3">${esc(v.party)}</div>
          <div class="kv"><span class="k">${esc(v.date)}</span><span class="v">${esc(v.amount)}</span></div>
        </a>`).join("") || empty("No records found")}</main>`;
      } catch (e) { root.innerHTML = top(title) + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (id === "new") return renderVoucherForm(kind, vtype);
    try {
      const d = await api("/api/mobile/voucher/" + id + "/");
      root.innerHTML = `${top(d.no, { fallback: "/" + kind })}
      <main class="page">
        <div class="h2">${esc(d.party)}</div>
        <div class="card">
          <div class="kv"><span class="k">Amount</span><span class="v num">${esc(d.amount)}</span></div>
          <div class="kv"><span class="k">Mode</span><span class="v">${esc(d.mode)}</span></div>
          <div class="kv"><span class="k">Against</span><span class="v">${esc(d.against || "—")}</span></div>
        </div>
        ${d.party_id ? `<a class="btn secondary" href="#/${vtype === "payment" ? "suppliers" : "customers"}/${d.party_id}">Party</a>` : ""}
      </main>`;
    } catch (e) { root.innerHTML = top(title) + `<main class="page">${failBox(e)}</main>`; }
  }
  function renderVoucherForm(kind, vtype) {
    const q = qs();
    const draft = { partyId: q.customer || q.supplier || "", partyName: "", partyCode: "" };
    root.innerHTML = `${top("New " + (vtype === "payment" ? "payment" : "receipt"), { fallback: "/" + kind })}
    <main class="page">
      <div class="field"><label>Party *</label>${pickHtml({ id: "pick", placeholder: vtype === "payment" ? "Select supplier" : "Select customer" })}</div>
      <div class="field"><label>Amount *</label><input id="amt" type="number" step="0.01"></div>
      <div class="field"><label>Against bills</label><input id="ag"></div>
      <div class="field"><label>Note</label><input id="note"></div>
      ${sticky("Save", "saveV")}
    </main>`;
    const pickBtn = document.getElementById("pick");
    if (draft.partyId) {
      api("/api/mobile/party/" + draft.partyId + "/").then((p) => {
        draft.partyName = p.name; draft.partyCode = p.code;
        setPick(pickBtn, p, vtype === "payment" ? "Select supplier" : "Select customer");
      }).catch(() => {});
    }
    pickBtn.onclick = function () {
      pickParty(vtype === "payment" ? "suppliers" : "customers", (p) => {
        draft.partyId = p.id;
        setPick(pickBtn, p, vtype === "payment" ? "Select supplier" : "Select customer");
      }, pickBtn);
    };
    document.getElementById("saveV").onclick = async () => {
      const btn = document.getElementById("saveV");
      if (btn.disabled) return;
      btn.disabled = true; btn.textContent = "Saving…";
      try {
        const res = await api("/api/mobile/vouchers/", { method: "POST", body: {
          vtype, party_id: draft.partyId, amount: document.getElementById("amt").value,
          against: document.getElementById("ag").value, note: document.getElementById("note").value,
        }});
        toast("Saved " + res.no);
        go("/" + kind + "/" + res.id, { replace: true });
      } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save"; }
    };
  }
  async function renderBookings(id) {
    navOn("more");
    if (!id) {
      root.innerHTML = top("Bookings", { fallback: "/more", right: can("bookings") ? iconPlus("/bookings/new") : "" }) + skel();
      try {
        const d = await api("/api/mobile/bookings/");
        root.innerHTML = `${top("Bookings", { fallback: "/more", right: can("bookings") ? iconPlus("/bookings/new") : "" })}
        <main class="page">${(d.bookings || []).map((b) => `<a class="card" href="#/bookings/${b.id}" style="display:block">
          <div style="display:flex;justify-content:space-between"><div class="num">${esc(b.no)}</div>${chipStatus(b.status)}</div>
          <div class="h3">${esc(b.party)}</div>
          <div class="kv"><span class="k">${esc(b.product)}</span><span class="v">${esc(b.qty)}</span></div>
        </a>`).join("") || empty("No records found")}</main>`;
      } catch (e) { root.innerHTML = top("Bookings") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (id === "new") return renderBookingForm();
    try {
      const d = await api("/api/mobile/booking/" + id + "/");
      root.innerHTML = `${top(d.booking_no, { fallback: "/bookings" })}
      <main class="page">
        ${chipStatus((d.status || "").toUpperCase())}
        <div class="h2" style="margin:8px 0">${esc(d.party)}</div>
        <div class="card">${(d.lines || []).map((ln) => `<div class="kv"><span class="k">${esc(ln.name)}</span>
          <span class="v">${esc(ln.remaining)} / ${esc(ln.qty)} @ ${esc(ln.booked_rate)}</span></div>`).join("")}</div>
        <div class="stack-actions">
          ${d.status === "draft" ? `<button class="btn" id="confirmBk">Confirm</button>` : ""}
          ${can("dispatch") && d.kind === "sale" ? `<a class="btn" href="#/dispatch/new?booking=${d.id}">Dispatch</a>` : ""}
          ${d.dispatch_id ? `<a class="btn secondary" href="#/dispatch/${d.dispatch_id}">Open dispatch</a>` : ""}
          <button class="btn danger" id="cancelBk">Cancel</button>
        </div>
      </main>`;
      const c = document.getElementById("confirmBk");
      if (c) c.onclick = async () => {
        try { await api("/api/mobile/booking/" + id + "/action/", { method: "POST", body: { action: "confirm" } }); toast("Confirmed"); renderBookings(id); }
        catch (e) { toast(e.message); }
      };
      const x = document.getElementById("cancelBk");
      if (x) x.onclick = async () => {
        if (!confirm("Cancel booking and release hold?")) return;
        try { await api("/api/mobile/booking/" + id + "/action/", { method: "POST", body: { action: "cancel" } }); toast("Cancelled"); go("/bookings", { replace: true }); }
        catch (e) { toast(e.message); }
      };
    } catch (e) { root.innerHTML = top("Booking") + `<main class="page">${failBox(e)}</main>`; }
  }
  function renderBookingForm() {
    const draft = { partyId: "", partyName: "", partyCode: "", lines: [] };
    function paint() {
      root.innerHTML = `${top("New booking", { fallback: "/bookings" })}
      <main class="page">
        <div class="field"><label>Customer *</label>${pickHtml({ id: "pick", name: draft.partyName, code: draft.partyCode, placeholder: "Select customer" })}</div>
        <div id="lines">${lineCardsHtml(draft.lines, ["qty", "rate"], { rateLabel: "Rate" })}</div>
        <button class="btn secondary" id="addLine">Add product</button>
        ${sticky("Save booking", "saveBk")}
      </main>`;
      bindLineCards(draft.lines, paint);
      document.getElementById("pick").onclick = function () {
        pickParty("customers", (p) => { draft.partyId = p.id; draft.partyName = p.name; draft.partyCode = p.code; paint(); }, this);
      };
      document.getElementById("addLine").onclick = function () {
        pickProduct((p) => { draft.lines.push(productLine(p, { rate: p.rate })); paint(); }, this);
      };
      document.getElementById("saveBk").onclick = () => confirmLines(draft.lines, { onOk: postBk });
      async function postBk() {
        const btn = document.getElementById("saveBk");
        if (!btn || btn.disabled) return;
        btn.disabled = true; btn.textContent = "Saving…";
        try {
          const res = await api("/api/booking/", { method: "POST", body: { party_id: draft.partyId, lines: draft.lines, status: "confirmed" } });
          toast("Booking saved");
          go("/bookings/" + res.id, { replace: true });
        } catch (e) { toast(e.message); btn.disabled = false; btn.textContent = "Save booking"; }
      }
    }
    paint();
  }
  function isoDateLocal(d) {
    d = d || new Date();
    const z = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + z(d.getMonth() + 1) + "-" + z(d.getDate());
  }
  function fmtIsoDate(iso) {
    const p = String(iso || "").split("-");
    const months = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
    const mon = months[Number(p[1]) - 1];
    if (!mon || !p[2]) return iso || "";
    return Number(p[2]) + " " + mon + " " + p[0];
  }
  function dateFieldHtml(id, value) {
    return `<div class="field"><label>Date</label>
      <div class="date-wrap">
        <input id="${id}" type="date" value="${esc(value)}" aria-label="Date">
        <span class="date-face" aria-hidden="true">${esc(fmtIsoDate(value))}</span>
      </div>
    </div>`;
  }
  function bindDateFace(id, onChange) {
    const el = document.getElementById(id);
    if (!el) return;
    el.oninput = function () {
      const face = this.parentElement.querySelector(".date-face");
      if (face) face.textContent = fmtIsoDate(this.value);
      if (onChange) onChange(this.value);
    };
  }
  function sortProductionEntries(rows) {
    return (rows || []).slice().sort((a, b) => {
      const dd = String(b.entry_date || "").localeCompare(String(a.entry_date || ""));
      if (dd) return dd;
      return (b.doc_no || 0) - (a.doc_no || 0);
    });
  }
  function productionCardHtml(x, opts) {
    opts = opts || {};
    const actions = opts.actions && can("production")
      ? `<div class="btn-row" style="margin-top:10px">
          <a class="btn secondary" href="#/production/${x.id}/edit">Modify</a>
          <button type="button" class="btn danger" data-del-pr="${x.id}" data-del-doc="${esc(x.doc_no)}">Delete</button>
        </div>` : "";
    return `<div class="card">
      <a href="#/production/${x.id}" style="display:block">
        <div class="num">#${esc(x.doc_no)}</div>
        <div class="h3">${esc(x.product || "Production")}</div>
        <div class="kv"><span class="k">${esc(x.date)}</span><span class="v">${esc(x.qty)}</span></div>
        ${x.remarks ? `<div class="meta">${esc(x.remarks)}</div>` : ""}
      </a>
      ${actions}
    </div>`;
  }
  function bindProductionDeletes(onGone) {
    root.querySelectorAll("[data-del-pr]").forEach((b) => {
      b.onclick = async () => {
        const pk = b.getAttribute("data-del-pr");
        const doc = b.getAttribute("data-del-doc") || pk;
        if (!confirm("Delete production #" + doc + "? Stock will reverse.")) return;
        try {
          await api("/api/mobile/production/" + pk + "/", { method: "DELETE" });
          toast("Deleted");
          if (onGone) onGone(pk);
        } catch (e) { toast(e.message); }
      };
    });
  }
  const VCH_INFO = `<svg class="icon-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><circle cx="12" cy="8" r="0.8" fill="currentColor" stroke="none"/></svg>`;
  let vchKeysBound = false;
  function vchQtyf(n) {
    const x = Number(n);
    return isFinite(x) ? String(Number(x.toFixed(4))) : "";
  }
  function normalizeBom(rows) {
    return (rows || []).map((b) => ({
      name: b.name || "",
      unit: b.unit || "",
      qty_per_unit: b.qty_per_unit != null ? b.qty_per_unit : b.per,
    }));
  }
  function vchLineModel(ln, extra) {
    return productLine({
      id: ln.product_id || ln.id,
      name: ln.name,
      code: ln.code || "",
      unit: ln.unit || "",
    }, Object.assign({
      key: "l" + (ln.id || Date.now()),
      qty: ln.qty == null ? "" : String(ln.qty),
      remarks: ln.remarks || "",
      stock: ln.stock != null && ln.stock !== "" ? String(ln.stock) : (ln.qty_on_hand != null ? String(ln.qty_on_hand) : ""),
      bom: normalizeBom(ln.bom),
      packing_material_id: ln.packing_material_id || "",
      packing_name: ln.packing_name || ln.reel || "",
      reel_qty: ln.reel_qty == null || ln.reel_qty === "" ? "" : String(ln.reel_qty),
    }, extra || {}));
  }
  function vchBomInner(ln) {
    const bom = ln.bom || [];
    if (!bom.length) {
      return `<p class="vch-rate">No composition on ${esc(ln.name || "this product")}. Add the BOM on the product master.</p>`;
    }
    const produced = Number(ln.qty) || 0;
    return bom.map((b) => {
      const per = Number(b.qty_per_unit);
      const need = produced && isFinite(per) ? vchQtyf(per * produced) + " " + (b.unit || "") : "—";
      const rate = isFinite(per) ? vchQtyf(per) : "";
      return `<div class="vch-bom-row"><span class="vch-bom-name">${esc(b.name)}</span><span class="num">${esc(need)}</span></div>
        <p class="vch-rate">${esc(rate)} ${esc(b.unit || "")} per 1 ${esc(ln.unit || "unit")} produced</p>`;
    }).join("");
  }
  function vchSummary(lines) {
    if (!lines.length) return { count: "Nothing to post", qty: "" };
    const count = lines.length === 1 ? "1 product" : lines.length + " products";
    const units = [];
    lines.forEach((l) => {
      const u = l.unit || "";
      if (units.indexOf(u) < 0) units.push(u);
    });
    if (units.length !== 1) return { count: count, qty: "Mixed units" };
    let sum = 0;
    lines.forEach((l) => { sum += Number(l.qty) || 0; });
    const unit = units[0];
    return { count: count, qty: (sum ? vchQtyf(sum) : "0") + (unit ? " " + unit : "") };
  }
  function vchStockCopy(ln) {
    if (ln.stock == null || ln.stock === "") return "Not loaded";
    return vchQtyf(ln.stock) + (ln.unit ? " " + ln.unit : "") + " on hand";
  }
  function vchLineHtml(ln, edit) {
    const bom = `<div class="vch-bom" data-bom><p class="vch-kicker">This line consumes</p>${vchBomInner(ln)}</div>`;
    const info = `<button type="button" class="vch-info" data-info aria-expanded="false" aria-haspopup="dialog" aria-label="Stock for ${esc(ln.name)}">${VCH_INFO}</button>`;
    if (!edit) {
      const pack = ln.packing_name
        ? `<div class="vch-pack-view"><span>${esc(ln.packing_name)}</span><span class="num">${ln.reel_qty ? esc(ln.reel_qty) : ""}</span></div>`
        : "";
      const note = ln.remarks ? `<p class="vch-help">${esc(ln.remarks)}</p>` : "";
      return `<article class="vch-line" data-i="${ln._i}">
        <div class="vch-line-top">
          <div class="vch-product">
            <span class="vch-kicker">Finished product</span>
            <span class="vch-product-name">${esc(ln.name)}</span>
          </div>
          ${info}
        </div>
        <div class="vch-qty-wrap">
          <div class="vch-qty-label">Quantity</div>
          <div class="vch-qty"><span class="vch-qty-val num">${esc(vchQtyf(ln.qty))}</span><span class="vch-unit">${esc(ln.unit || "")}</span></div>
        </div>
        ${bom}${pack}${note}
      </article>`;
    }
    const packBtn = pickHtml({
      id: "pack-" + ln.key,
      name: ln.packing_name,
      placeholder: "Packing material",
    });
    return `<article class="vch-line" data-line="${esc(ln.key)}">
      <div class="vch-line-top">
        <button type="button" class="vch-product" data-change aria-haspopup="dialog" aria-label="Change ${esc(ln.name)}">
          <span class="vch-kicker">Finished product</span>
          <span class="vch-product-name">${esc(ln.name)}</span>
          <span class="vch-hint">Change</span>
        </button>
        ${info}
        <button type="button" class="vch-remove" data-del aria-label="Remove ${esc(ln.name)}">Remove</button>
      </div>
      <div class="vch-qty-wrap">
        <label class="vch-qty-label" for="qty-${esc(ln.key)}">Quantity</label>
        <div class="vch-qty">
          <input id="qty-${esc(ln.key)}" data-qty inputmode="decimal" autocomplete="off" value="${esc(ln.qty)}" aria-label="Quantity in ${esc(ln.unit || "")}" />
          <span class="vch-unit">${esc(ln.unit || "")}</span>
        </div>
      </div>
      ${bom}
      <div class="vch-pack">
        <div class="field">
          <label>Packing material</label>
          ${packBtn}
        </div>
        <div class="field">
          <label for="pm-${esc(ln.key)}">No. of PM</label>
          <input id="pm-${esc(ln.key)}" data-reel inputmode="numeric" value="${esc(ln.reel_qty || "")}" />
        </div>
      </div>
      <div class="field vch-line-note">
        <label for="rmk-${esc(ln.key)}">Line remarks</label>
        <input id="rmk-${esc(ln.key)}" data-rmk maxlength="200" value="${esc(ln.remarks || "")}" />
      </div>
    </article>`;
  }
  function bindVchKeys() {
    if (vchKeysBound) return;
    vchKeysBound = true;
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      const pop = document.getElementById("vchInfo");
      if (pop && pop.classList.contains("open")) { e.preventDefault(); closeVchInfo(); }
    });
  }
  function ensureVchInfo() {
    if (document.getElementById("vchInfo")) return;
    const bg = document.createElement("button");
    bg.className = "vch-pop-bg";
    bg.type = "button";
    bg.id = "vchInfoBg";
    bg.setAttribute("aria-label", "Close stock");
    const pop = document.createElement("div");
    pop.className = "vch-pop";
    pop.id = "vchInfo";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-modal", "true");
    pop.setAttribute("aria-hidden", "true");
    pop.setAttribute("aria-labelledby", "vchInfoTitle");
    pop.innerHTML = `<div class="vch-pop-top"><p class="vch-kicker">Stock</p>
      <button type="button" class="icon-btn" id="vchInfoClose" aria-label="Close">${svg('<path d="M6 6l12 12M18 6L6 18"/>')}</button></div>
      <h2 id="vchInfoTitle"></h2><p class="vch-pop-copy" id="vchInfoBody"></p>`;
    document.body.appendChild(bg);
    document.body.appendChild(pop);
    bg.addEventListener("click", closeVchInfo);
    document.getElementById("vchInfoClose").addEventListener("click", closeVchInfo);
    bindVchKeys();
  }
  function closeVchInfo() {
    const pop = document.getElementById("vchInfo");
    const bg = document.getElementById("vchInfoBg");
    if (!pop || !pop.classList.contains("open")) return;
    pop.classList.remove("open");
    if (bg) bg.classList.remove("open");
    pop.setAttribute("aria-hidden", "true");
    document.querySelectorAll("[data-info]").forEach((b) => b.setAttribute("aria-expanded", "false"));
    setPageInert(false);
  }
  function openVchInfo(ln, btn) {
    ensureVchInfo();
    document.getElementById("vchInfoTitle").textContent = ln.name || "Product";
    document.getElementById("vchInfoBody").textContent = vchStockCopy(ln);
    document.querySelectorAll("[data-info]").forEach((b) => b.setAttribute("aria-expanded", "false"));
    if (btn) btn.setAttribute("aria-expanded", "true");
    const pop = document.getElementById("vchInfo");
    const bg = document.getElementById("vchInfoBg");
    pop.setAttribute("aria-hidden", "false");
    if (bg) bg.classList.add("open");
    pop.classList.add("open");
    setPageInert(true);
    const close = document.getElementById("vchInfoClose");
    if (close) close.focus();
  }
  function pickFinished(title, cb, opener) {
    openSearchMenu({
      title: title,
      placeholder: "Product name or number…",
      opener: opener,
      fetch: (q) => api("/api/mobile/lookups/?kind=products&with=bom&q=" + encodeURIComponent(q)).then((d) => d.items || []),
      onPick: (item) => { if (cb) cb(item); },
    });
  }
  function pickPacking(cb, opener) {
    openSearchMenu({
      title: "Packing material",
      placeholder: "Packing material…",
      opener: opener,
      fetch: (q) => api("/api/mobile/lookups/?kind=packing&q=" + encodeURIComponent(q)).then((d) => {
        const items = d.items || [];
        if (q) return items;
        return [{ id: "", name: "No packing", code: "" }].concat(items);
      }),
      onPick: (item) => { if (cb) cb(item); },
    });
  }
  function bindVchInfo(lines) {
    root.querySelectorAll("[data-info]").forEach((b) => {
      b.onclick = (ev) => {
        ev.stopPropagation();
        const article = b.closest("[data-i]");
        const ln = article ? lines[+article.getAttribute("data-i")] : null;
        if (ln) openVchInfo(ln, b);
      };
    });
  }
  async function renderProduction(id, mode) {
    navOn("more");
    if (!id) {
      root.innerHTML = top("Production", { fallback: "/more", right: can("production") ? iconPlus("/production/new") : "" }) + skel();
      try {
        const d = await api("/api/mobile/production/");
        const rows = sortProductionEntries(d.entries);
        root.innerHTML = `${top("Production", { fallback: "/more", right: can("production") ? iconPlus("/production/new") : "" })}
        <main class="page">${rows.map((x) => productionCardHtml(x, { actions: true })).join("") || empty("No records found")}</main>`;
        bindProductionDeletes(() => renderProduction());
      } catch (e) { root.innerHTML = top("Production") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (id === "new" || mode === "edit") return renderProductionForm(id === "new" ? null : id);
    try {
      const d = await api("/api/mobile/production/" + id + "/");
      const lines = (d.lines || []).map((ln, i) => vchLineModel(ln, { _i: i }));
      const editBtn = can("production")
        ? `<a class="icon-btn" href="#/production/${id}/edit" aria-label="Modify">${svg('<path d="M4 20h4l10-10-4-4L4 16v4zM14 6l4 4"/>')}</a>`
        : "";
      root.innerHTML = `${top("Production", { fallback: "/production", sub: "Doc #" + d.doc_no, right: editBtn })}
      <main class="page vch">
        <section class="vch-group vch-pad">
          <div class="vch-doc">
            <div><p class="vch-kicker">Voucher</p><h1 class="vch-no">#${esc(d.doc_no)}</h1></div>
            <div><p class="vch-kicker">Date</p><p class="vch-date">${esc(d.date)}</p></div>
          </div>
          ${d.remarks ? `<p class="vch-note">${esc(d.remarks)}</p>` : ""}
        </section>
        <section class="vch-group">${lines.map((ln) => vchLineHtml(ln, false)).join("") || `<p class="vch-empty">No finished product on this voucher yet.</p>`}</section>
        ${can("production") ? `<div class="stack-actions">
          <a class="btn" href="#/production/${id}/edit">Modify</a>
          <button type="button" class="btn danger" id="delPr">Delete</button>
        </div>` : ""}
      </main>`;
      bindVchInfo(lines);
      const del = document.getElementById("delPr");
      if (del) del.onclick = async () => {
        if (!confirm("Delete production #" + d.doc_no + "? Stock will reverse.")) return;
        try {
          await api("/api/mobile/production/" + id + "/", { method: "DELETE" });
          toast("Deleted");
          go("/production", { replace: true });
        } catch (e) { toast(e.message); }
      };
    } catch (e) { root.innerHTML = top("Production") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderProductionForm(id) {
    let existing = null;
    let docNo = "";
    if (id) {
      try { existing = await api("/api/mobile/production/" + id + "/"); }
      catch (e) { root.innerHTML = top("Production") + `<main class="page">${failBox(e)}</main>`; return; }
      docNo = existing.doc_no || "";
    } else {
      try {
        const d = await api("/api/mobile/production/?limit=1");
        docNo = d.next_doc_no || "";
      } catch (e) { docNo = ""; }
    }
    const draft = {
      lines: (existing && existing.lines ? existing.lines : []).map((ln) => vchLineModel(ln)),
      remarks: (existing && existing.remarks) || "",
      date: (existing && existing.entry_date) || isoDateLocal(),
    };
    function readDom() {
      const rmk = document.getElementById("rmk");
      const dt = document.getElementById("prDate");
      if (rmk) draft.remarks = rmk.value;
      if (dt && dt.value) draft.date = dt.value;
      root.querySelectorAll("[data-line]").forEach((el) => {
        const ln = draft.lines.find((l) => l.key === el.getAttribute("data-line"));
        if (!ln) return;
        const q = el.querySelector("[data-qty]");
        const r = el.querySelector("[data-rmk]");
        const n = el.querySelector("[data-reel]");
        if (q) ln.qty = q.value;
        if (r) ln.remarks = r.value;
        if (n) ln.reel_qty = n.value;
      });
    }
    function showErr(msg) {
      const el = document.getElementById("vchErr");
      if (!el) { toast(msg); return; }
      el.hidden = false;
      el.textContent = msg;
    }
    function clearErr() {
      const el = document.getElementById("vchErr");
      if (!el) return;
      el.hidden = true;
      el.textContent = "";
    }
    function paintSummary() {
      const s = vchSummary(draft.lines);
      const c = document.getElementById("saveCount");
      const q = document.getElementById("saveQty");
      if (c) c.textContent = s.count;
      if (q) q.textContent = s.qty;
    }
    function validate() {
      readDom();
      if (!draft.date) return "Enter the voucher date.";
      if (!draft.lines.length) return "Add at least one product.";
      for (let i = 0; i < draft.lines.length; i++) {
        const ln = draft.lines[i];
        const name = ln.name || "A line";
        if (!ln.qty || !(Number(ln.qty) > 0)) return name + " needs a quantity above zero.";
        const raw = String(ln.reel_qty || "").trim();
        const packed = !!ln.packing_material_id;
        if (raw && !packed) return "Pick the packing material for " + name + ".";
        if ((packed && (!raw || Number(raw) < 1)) || (raw && !/^\d+$/.test(raw))) {
          return "No. of PM for " + name + " must be a whole number.";
        }
      }
      return "";
    }
    function applyPicked(ln, p) {
      ln.product_id = p.id;
      ln.name = p.name || "";
      ln.code = p.code || "";
      ln.unit = p.unit || "";
      ln.stock = p.qty != null ? String(p.qty) : "";
      ln.bom = normalizeBom(p.bom);
    }
    function paint() {
      if (document.getElementById("rmk") || document.querySelector("[data-line]")) readDom();
      closeVchInfo();
      const sum = vchSummary(draft.lines);
      const sub = docNo ? "Doc #" + docNo : "New";
      root.innerHTML = `${top("Production", { fallback: "/production", sub: sub })}
      <main class="page vch">
        <section class="vch-group vch-pad" data-od-id="voucher-header">
          <div class="vch-doc">
            <div>
              <p class="vch-kicker">Voucher</p>
              <h1 class="vch-no">#${esc(docNo || "—")}</h1>
            </div>
            ${dateFieldHtml("prDate", draft.date)}
          </div>
          <div class="field vch-remarks">
            <label for="rmk">Voucher remarks</label>
            <textarea id="rmk" maxlength="200" rows="2">${esc(draft.remarks)}</textarea>
          </div>
        </section>
        <section class="vch-group" data-od-id="lines">
          <div id="lineList">${draft.lines.length
            ? draft.lines.map((ln) => vchLineHtml(ln, true)).join("")
            : `<p class="vch-empty">No finished product on this voucher yet.</p>`}</div>
          <button type="button" class="vch-add" id="addProduct" aria-label="Add product">${svg('<path d="M12 5v14M5 12h14"/>')}Add product</button>
        </section>
        <div class="sticky-save">
          <p class="vch-err" id="vchErr" hidden></p>
          <div class="vch-save-meta">
            <span id="saveCount">${esc(sum.count)}</span>
            <span class="num" id="saveQty">${esc(sum.qty)}</span>
          </div>
          <button class="btn" type="button" id="savePr">Save production</button>
        </div>
      </main>`;
      bindDateFace("prDate", (v) => { draft.date = v; clearErr(); });
      const rmk = document.getElementById("rmk");
      if (rmk) rmk.oninput = () => { draft.remarks = rmk.value; clearErr(); };
      const list = document.getElementById("lineList");
      list.addEventListener("input", (e) => {
        const article = e.target.closest("[data-line]");
        if (!article) return;
        const ln = draft.lines.find((l) => l.key === article.getAttribute("data-line"));
        if (!ln) return;
        clearErr();
        if (e.target.matches("[data-qty]")) {
          ln.qty = e.target.value;
          const box = article.querySelector("[data-bom]");
          if (box) box.innerHTML = `<p class="vch-kicker">This line consumes</p>${vchBomInner(ln)}`;
          paintSummary();
        } else if (e.target.matches("[data-rmk]")) {
          ln.remarks = e.target.value;
        } else if (e.target.matches("[data-reel]")) {
          ln.reel_qty = e.target.value;
        }
      });
      list.addEventListener("click", (e) => {
        const article = e.target.closest("[data-line]");
        const ln = article ? draft.lines.find((l) => l.key === article.getAttribute("data-line")) : null;
        if (!ln) return;
        const infoBtn = e.target.closest("[data-info]");
        if (infoBtn) { openVchInfo(ln, infoBtn); return; }
        if (e.target.closest("[data-del]")) {
          if (!confirm("Remove " + (ln.name || "this line") + " from this voucher?")) return;
          draft.lines = draft.lines.filter((l) => l.key !== ln.key);
          paint();
          return;
        }
        if (e.target.closest("[data-change]")) {
          pickFinished("Finished product", (p) => { applyPicked(ln, p); paint(); }, e.target.closest("[data-change]"));
          return;
        }
        const packBtn = e.target.closest(".pick");
        if (packBtn) {
          pickPacking((item) => {
            if (!item.id) {
              ln.packing_material_id = "";
              ln.packing_name = "";
              ln.reel_qty = "";
            } else {
              ln.packing_material_id = item.id;
              ln.packing_name = item.name || "";
            }
            paint();
          }, packBtn);
        }
      });
      document.getElementById("addProduct").onclick = function () {
        pickFinished("Add product", (p) => {
          draft.lines.push(productLine(p, {
            key: "l" + Date.now(),
            qty: "",
            remarks: "",
            stock: p.qty != null ? String(p.qty) : "0",
            bom: normalizeBom(p.bom),
            packing_material_id: "",
            packing_name: "",
            reel_qty: "",
          }));
          paint();
          const added = document.querySelector("[data-line]:last-child [data-qty]");
          if (added) added.focus();
        }, this);
      };
      document.getElementById("savePr").onclick = () => {
        const msg = validate();
        if (msg) { showErr(msg); return; }
        clearErr();
        confirmLines(draft.lines.map((ln) => ({
          name: ln.name + (ln.packing_name ? " · " + ln.packing_name : ""),
          qty: ln.qty,
          unit: ln.unit,
        })), { title: "Check production", onOk: postPr });
      };
      async function postPr() {
        const btn = document.getElementById("savePr");
        if (!btn || btn.disabled) return;
        btn.disabled = true; btn.textContent = "Saving…";
        readDom();
        try {
          const body = {
            lines: draft.lines.map((ln) => {
              const row = {
                product_id: ln.product_id,
                qty: ln.qty,
                remarks: ln.remarks || "",
              };
              if (ln.packing_material_id) {
                row.packing_material_id = ln.packing_material_id;
                row.reel_qty = String(ln.reel_qty || "").trim();
              }
              return row;
            }),
            remarks: (document.getElementById("rmk").value || "").slice(0, 200),
            entry_date: document.getElementById("prDate").value,
          };
          const res = id
            ? await api("/api/mobile/production/" + id + "/", { method: "POST", body })
            : await api("/api/mobile/production/", { method: "POST", body });
          const no = res.doc_no || docNo;
          toast((id ? "Production updated" : "Production posted") + (no ? " · #" + no : ""));
          go("/production/" + (res.id || id), { replace: true });
        } catch (e) {
          showErr(e.message);
          toast(e.message);
          btn.disabled = false;
          btn.textContent = "Save production";
        }
      }
    }
    paint();
  }

  async function renderMaterials() {
    navOn("more");
    root.innerHTML = top("Materials", { fallback: "/more" }) + skel();
    try {
      const d = await api("/api/mobile/materials/");
      function block(title, block) {
        if (!block) return "";
        return `<div class="sec">${esc(title)}</div><div class="card">${(block.rows || []).map((r) =>
          `<div class="kv"><span class="k">${esc(r.label)}</span><span class="v">${esc(r.qty)}</span></div>`).join("")}</div>`;
      }
      root.innerHTML = `${top("Materials", { fallback: "/more" })}<main class="page">${block("Raw material", d.raw)}${block("Finished goods", d.finished)}</main>`;
    } catch (e) { root.innerHTML = top("Materials") + `<main class="page">${failBox(e)}</main>`; }
  }

  /* ───── EXPENSES ───── */
  async function renderExpenses(kind, id) {
    navOn("more");
    if (!kind) {
      root.innerHTML = top("Expenses", { fallback: "/more" }) + skel();
      try {
        const d = await api("/api/mobile/expenses/");
        const k = d.kpis || {};
        root.innerHTML = `${top("Expenses", { fallback: "/more" })}
        <main class="page">
          <div class="kpis">
            <div class="kpi"><div class="lbl">Today</div><div class="val">${esc(k.today)}</div></div>
            <div class="kpi"><div class="lbl">This month</div><div class="val">${esc(k.month)}</div></div>
            <div class="kpi"><div class="lbl">Pending</div><div class="val">${esc(k.pending)}</div></div>
          </div>
          ${d.can && d.can.electricity ? `<a class="more-link" href="#/expenses/electricity"><span>Electricity</span><span class="arrow">›</span></a>` : ""}
          ${d.can && d.can.salary ? `<a class="more-link" href="#/expenses/salary"><span>Salary</span><span class="arrow">›</span></a>` : ""}
          ${d.can && d.can.salary ? `<a class="more-link" href="#/expenses/dihadi"><span>Dihadi</span><span class="arrow">›</span></a>` : ""}
          ${d.can && d.can.commission ? `<a class="more-link" href="#/expenses/commission"><span>Commission</span><span class="arrow">›</span></a>` : ""}
          ${d.can && d.can.other ? `<a class="more-link" href="#/expenses/other"><span>Other</span><span class="arrow">›</span></a>` : ""}
        </main>`;
      } catch (e) { root.innerHTML = top("Expenses") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    root.innerHTML = top(kind, { fallback: "/expenses" }) + skel();
    try {
      const d = await api("/api/mobile/expenses/?kind=" + encodeURIComponent(kind));
      root.innerHTML = `${top(kind, { fallback: "/expenses" })}
      <main class="page">${(d.rows || []).map((r) => `<div class="card">
        <div class="h3">${esc(r.name || r.no)}</div>
        <div class="kv"><span class="k">${esc(r.status || "")} ${esc(r.due || "")}</span><span class="v">${esc(r.amount)}</span></div>
        ${r.can_pay ? `<div class="stack-actions"><button class="btn" data-pay="${r.id}">Pay</button><button class="btn danger" data-cancel="${r.id}">Cancel</button></div>` : ""}
      </div>`).join("") || empty("No records found")}</main>`;
      root.querySelectorAll("[data-pay]").forEach((b) => {
        b.onclick = async () => {
          b.disabled = true; b.textContent = "Saving…";
          try { await api("/api/mobile/expenses/action/", { method: "POST", body: { kind, id: b.dataset.pay, action: "pay" } }); toast("Paid"); renderExpenses(kind); }
          catch (e) { toast(e.message); b.disabled = false; b.textContent = "Pay"; }
        };
      });
      root.querySelectorAll("[data-cancel]").forEach((b) => {
        b.onclick = async () => {
          if (!confirm("Cancel this entry?")) return;
          try { await api("/api/mobile/expenses/action/", { method: "POST", body: { kind, id: b.dataset.cancel, action: "cancel" } }); toast("Cancelled"); renderExpenses(kind); }
          catch (e) { toast(e.message); }
        };
      });
    } catch (e) { root.innerHTML = top(kind) + `<main class="page">${failBox(e)}</main>`; }
  }

  /* ───── REPORTS / ANALYTICS / SEARCH / NOTIFS / SETTINGS ───── */
  async function renderReports(kind) {
    navOn("more");
    const range = qs().range || "today";
    root.innerHTML = top("Reports", { fallback: "/more" }) + skel();
    try {
      const d = await api("/api/mobile/reports/?range=" + encodeURIComponent(range) + (kind ? "&kind=" + encodeURIComponent(kind) : ""));
      const pills = [["today","Today"],["yesterday","Yesterday"],["week","This week"],["month","This month"]];
      const alias = { "receivable-statement": "receivables", "payable-statement": "payables", "sales-book": "sales", "purchase-book": "purchase" };
      const cardKey = alias[kind] || kind;
      root.innerHTML = `${top(kind ? (d.summary && d.summary.title) || kind : "Reports", { fallback: kind ? "/reports" : "/more" })}
      <main class="page">
        ${filters(pills, d.range, "data-range")}
        ${d.summary && d.summary.title ? `<div class="total-bar"><div class="lbl">${esc(d.summary.title)}</div><div class="amt">${esc(d.summary.total)}</div></div>` : ""}
        ${(d.rows || []).map((r) => `<a class="report-row" href="#${esc(r.route)}"><div class="h3">${esc(r.title)}</div><div class="kv"><span class="k">${esc(r.sub)}</span><span class="v">${esc(r.value)}</span></div></a>`).join("")}
        ${!kind ? `<div class="card">${(d.cards || []).map((c) => `<a class="more-link" href="#/reports/${c.key}"><span>${esc(c.label)}</span><span class="arrow">›</span></a>`).join("")}</div>` : ""}
        ${kind && (d.cards || []).filter((c) => (c.key === kind || c.key === cardKey) && c.view_url).map((c) =>
          `<a class="btn secondary" href="${esc(c.view_url)}" style="margin-top:10px">Open desktop report</a>
           <a class="btn ghost" href="${esc(c.csv_url)}">CSV</a>`).join("")}
      </main>`;
      root.querySelectorAll("[data-range]").forEach((b) => {
        b.onclick = () => go("/reports" + (kind ? "/" + kind : "") + "?range=" + b.getAttribute("data-range"));
      });
    } catch (e) { root.innerHTML = top("Reports") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderAnalytics(section) {
    navOn("more");
    const tabs = [];
    if (can("report.sales") || can("bills")) tabs.push(["sales", "sales"]);
    if (can("report.purchase") || can("purchases")) tabs.push(["purchase", "purchase"]);
    if (can("report.stock") || can("products")) tabs.push(["inventory", "inventory"]);
    if (can("report.stock") || can("production")) tabs.push(["factory", "factory"]);
    if (can("report.cost_margin")) tabs.push(["profit", "profit"]);
    if (!tabs.length) {
      root.innerHTML = top("Analytics", { fallback: "/more" }) + `<main class="page">${empty("You don't have access to that.")}</main>`;
      return;
    }
    const allowed = tabs.map((t) => t[0]);
    section = section || allowed[0];
    if (allowed.indexOf(section) < 0) section = allowed[0];
    root.innerHTML = top("Analytics", { fallback: "/more" }) + skel();
    try {
      const d = await api("/api/mobile/analytics/?section=" + encodeURIComponent(section));
      let body = filters(tabs, section, "data-sec");
      if (section === "sales" || section === "purchase") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Today</div><div class="val">${esc(d.today)}</div></div>
          <div class="kpi"><div class="lbl">This month</div><div class="val">${esc(d.month)}</div></div></div>
          <div class="card"><canvas class="chart" id="c"></canvas></div>
          <div class="card">${((d.customers || d.suppliers || d.products) || []).map((c) => `<div class="kv"><span class="k">${esc(c.name)}</span><span class="v">${esc(c.total)}</span></div>`).join("")}</div>`;
      } else if (section === "inventory") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Raw</div><div class="val">${esc(d.raw_qty)}</div></div>
          <div class="kpi"><div class="lbl">Finished</div><div class="val">${esc(d.finished_qty)}</div></div>
          <div class="kpi"><div class="lbl">Low</div><div class="val">${esc(d.low)}</div></div></div>`;
      } else if (section === "factory") {
        body += (d.raw ? `<div class="sec">Raw</div><div class="card">${(d.raw.rows || []).map((r) => `<div class="kv"><span class="k">${esc(r.label)}</span><span class="v">${esc(r.qty)}</span></div>`).join("")}</div>` : "");
      } else if (section === "profit") {
        body += `<div class="kpis"><div class="kpi"><div class="lbl">Revenue</div><div class="val">${esc(d.revenue)}</div></div>
          <div class="kpi"><div class="lbl">Gross</div><div class="val">${esc(d.gross)}</div></div></div>
          <p class="muted">${esc(d.note || "")}</p>`;
      }
      root.innerHTML = top("Analytics", { fallback: "/more" }) + `<main class="page">${body}</main>`;
      root.querySelectorAll("[data-sec]").forEach((b) => { b.onclick = () => go("/analytics/" + b.getAttribute("data-sec")); });
      if (d.trend && cfg.chart) await loadChart().catch(() => {});
      if (d.trend && window.Chart) {
        const canvas = document.getElementById("c");
        if (state.chart) { try { state.chart.destroy(); } catch (e) {} }
        if (canvas) {
          const cfgC = { type: "bar", data: { labels: d.trend.labels || [], datasets: [{ data: d.trend.values || [], backgroundColor: "#0071e3", borderRadius: 6, maxBarThickness: 28 }] },
            options: { plugins: { legend: { display: false } }, scales: { x: { grid: { display: false } }, y: { grid: { color: "#e8e8ed" }, ticks: { display: false } } }, responsive: true, maintainAspectRatio: false } };
          state.chart = new Chart(canvas, window.INR ? INR.moneyChart(cfgC) : cfgC);
        }
      }
    } catch (e) { root.innerHTML = top("Analytics") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderSearch() {
    navOn("more");
    if (!hasNav("search")) {
      root.innerHTML = top("Search", { fallback: "/more" }) + `<main class="page">${empty("You don't have access to that.")}</main>`;
      return;
    }
    root.innerHTML = `${top("Search", { fallback: "/more" })}
    <main class="page">${searchBarHtml({ id: "q", placeholder: "Search slips, parties, products, invoices…", autofocus: true })}<div id="results"></div></main>`;
    const q = document.getElementById("q");
    let t = 0;
    async function run() {
      try {
        const d = await api("/api/mobile/search/?q=" + encodeURIComponent(q.value.trim()));
        document.getElementById("results").innerHTML = (d.groups || []).map((g) =>
          `<div class="sec">${esc(g.label)}</div><div class="card">${g.items.map((i) =>
            `<a class="list-item" href="#${esc(i.route)}"><div class="grow"><div class="t">${esc(i.title)}</div><div class="s">${esc(i.subtitle)}</div></div></a>`
          ).join("")}</div>`
        ).join("") || (q.value.trim() ? empty("No matches") : "");
      } catch (e) { document.getElementById("results").innerHTML = failBox(e); }
    }
    bindSearchBar(q, () => { clearTimeout(t); t = setTimeout(run, 180); });
  }
  async function renderNotes(tab) {
    navOn("more");
    tab = tab || "all";
    root.innerHTML = top("Notifications", { fallback: "/more" }) + skel();
    try {
      const d = await api("/api/mobile/notifications/?tab=" + encodeURIComponent(tab));
      root.innerHTML = `${top("Notifications", { fallback: "/more" })}
      <main class="page">
        ${filters([["all","All"],["unread","Unread"],["critical","Critical"],["action","Action"]], tab)}
        <button class="btn secondary" id="readAll">Mark all read</button>
        <div class="card">${(d.notifications || []).map((n) => `<a class="list-item" href="#${esc(n.route)}" data-id="${n.id}">
          <div class="grow"><div class="t">${esc(n.title)}</div><div class="s">${esc(n.message)}</div>
          <div class="muted">${esc(n.category)} · ${esc(n.at)}</div></div>
          ${n.unread ? `<span class="chip info">new</span>` : ""}
        </a>`).join("") || empty("No notifications")}</div>
      </main>`;
      bindPills((v) => go("/notifications/" + v));
      document.getElementById("readAll").onclick = async () => { await api("/api/mobile/notifications/read-all/", { method: "POST", body: {} }); if (state.boot) state.boot.unread = 0; tick(); };
      root.querySelectorAll("[data-id]").forEach((a) => {
        a.addEventListener("click", () => { api("/api/mobile/notifications/" + a.dataset.id + "/read/", { method: "POST", body: {} }); });
      });
    } catch (e) { root.innerHTML = top("Notifications") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderPrefs() {
    root.innerHTML = top("Notification settings", { fallback: "/more" }) + skel();
    try {
      const d = await api("/api/mobile/notifications/prefs/");
      root.innerHTML = `${top("Notification settings", { fallback: "/more" })}
      <main class="page"><div class="card">${Object.keys(d.channels || {}).map((k) => {
        const c = d.channels[k];
        return `<div class="pref"><div class="grow"><div class="t">${esc((d.labels && d.labels[k]) || k)}</div></div>
          <button class="toggle ${c.in_app ? "on" : ""}" data-kind="${esc(k)}"><i></i></button></div>`;
      }).join("") || empty("No notification grants")}<p class="muted">${esc(d.push_note || "")}</p></div></main>`;
      root.querySelectorAll(".toggle").forEach((b) => {
        b.onclick = async () => {
          const kind = b.dataset.kind;
          d.channels[kind].in_app = !d.channels[kind].in_app;
          b.classList.toggle("on", d.channels[kind].in_app);
          await api("/api/mobile/notifications/prefs/", { method: "POST", body: { channels: d.channels } });
        };
      });
    } catch (e) { root.innerHTML = top("Settings") + `<main class="page">${failBox(e)}</main>`; }
  }
  async function renderSettings(section) {
    navOn("more");
    if (section === "notifications") return renderPrefs();
    if (section === "company") {
      if (!can("company")) { root.innerHTML = top("Company") + `<main class="page">${empty("No access")}</main>`; return; }
      try {
        const d = await api("/api/mobile/company/");
        root.innerHTML = `${top("Company", { fallback: "/more" })}
        <main class="page">
          <div class="field"><label>Name</label><input id="name" value="${esc(d.name)}"></div>
          <div class="field"><label>GSTIN</label><input id="gstin" value="${esc(d.gstin)}"></div>
          <div class="field"><label>Phone</label><input id="phone" value="${esc(d.phone)}"></div>
          <div class="field"><label>Low-stock threshold</label><input id="thr" value="${esc(d.low_stock_threshold)}"></div>
          ${sticky("Save", "saveCo")}
          <a class="btn secondary" href="/settings/company/">Open desktop</a>
        </main>`;
        document.getElementById("saveCo").onclick = async () => {
          try {
            await api("/api/mobile/company/", { method: "POST", body: {
              name: document.getElementById("name").value, gstin: document.getElementById("gstin").value,
              phone: document.getElementById("phone").value, low_stock_threshold: document.getElementById("thr").value,
            }});
            toast("Saved");
          } catch (e) { toast(e.message); }
        };
      } catch (e) { root.innerHTML = top("Company") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (section === "users") {
      if (!can("users")) { root.innerHTML = top("Users") + `<main class="page">${empty("No access")}</main>`; return; }
      try {
        const d = await api("/api/mobile/users/");
        root.innerHTML = `${top("Users", { fallback: "/more" })}
        <main class="page">${(d.users || []).map((u) => `<div class="card"><div class="h3">${esc(u.name)}</div>
          <div class="muted">${esc(u.username)}${u.is_owner ? " · Owner" : ""}</div></div>`).join("")}
          <a class="btn secondary" href="/settings/users/">Open desktop user manager</a></main>`;
      } catch (e) { root.innerHTML = top("Users") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    if (section === "devices") {
      try {
        const d = await api("/api/mobile/devices/");
        root.innerHTML = `${top("Devices", { fallback: "/more" })}
        <main class="page">${(d.sessions || []).map((s) => `<div class="card"><div class="h3">${esc(s.label)}</div>
          <div class="muted">${esc(s.user)} · ${esc(s.ip)}</div></div>`).join("")}
          ${can("devices") ? `<a class="btn secondary" href="/settings/devices/">Open desktop devices</a>` : ""}</main>`;
      } catch (e) { root.innerHTML = top("Devices") + `<main class="page">${failBox(e)}</main>`; }
      return;
    }
    root.innerHTML = top("Settings") + `<main class="page">${empty("Unknown settings page")}</main>`;
  }
  function renderSecurity() {
    root.innerHTML = `${top("Security", { fallback: "/more" })}
    <main class="page">
      <a class="more-link" href="/security/"><span>My Security (2FA, sessions)</span><span class="arrow">›</span></a>
      <p class="muted">Authenticator setup and recovery codes use the existing signed-in security screens.</p>
    </main>`;
  }
  function renderEinvoice() {
    root.innerHTML = `${top("E-invoice JSON", { fallback: "/more" })}
    <main class="page">
      <p class="muted">Bulk NIC ZIP download lives on desktop. Live GSTZen IRN is not wired.</p>
      <a class="btn" href="/utility/einvoice-json/">Open desktop utility</a>
    </main>`;
  }

  let tickGen = 0;
  async function tick() {
    const gen = ++tickGen;
    closeSearchMenu();
    closeConfirmSheet();
    const p = parts();
    const head = p[0] || "";
    if (head !== "scan" || p[1] === "debug") stopCamera();
    navOn(tabFor(route()));
    try {
      if (!head) await renderHome();
      else if (head === "scan" && p[1] === "debug") await renderScanDebug();
      else if (head === "scan") await renderScan();
      else if (head === "stock") await renderStock(p[1]);
      else if (head === "dispatches") await renderDispatches();
      else if (head === "dispatch") await renderDispatch(p[1]);
      else if (head === "more") renderMore();
      else if (head === "customers") await (p[1] ? renderPartyDetail("customers", p[1], p[2]) : renderPartyList("customers"));
      else if (head === "suppliers") await (p[1] ? renderPartyDetail("suppliers", p[1], p[2]) : renderPartyList("suppliers"));
      else if (head === "party") await renderPartyDetail("customers", p[1], p[2]);
      else if (head === "products") await renderProducts(p[1], p[2]);
      else if (head === "sales") await renderSales(p[1], p[2]);
      else if (head === "purchases") await renderPurchases(p[1]);
      else if (head === "receipts") await renderVoucher("receipts", p[1]);
      else if (head === "payments") await renderVoucher("payments", p[1]);
      else if (head === "bookings") await renderBookings(p[1]);
      else if (head === "production") await renderProduction(p[1], p[2]);
      else if (head === "materials") await renderMaterials();
      else if (head === "expenses") await renderExpenses(p[1], p[2]);
      else if (head === "reports") await renderReports(p[1]);
      else if (head === "analytics") await renderAnalytics(p[1]);
      else if (head === "search") await renderSearch();
      else if (head === "notifications") await renderNotes(p[1]);
      else if (head === "settings") await renderSettings(p[1]);
      else if (head === "security") renderSecurity();
      else if (head === "utility") renderEinvoice();
      else {
        root.innerHTML = `${top("Page not found", { fallback: "/" })}<main class="page"><h1 class="h2">Page not found</h1>
          <p class="muted">The route “${esc(pathOnly(route()))}” does not exist.</p>
          <a class="btn" href="#/">Go Home</a></main>`;
      }
    } catch (e) {
      if (gen !== tickGen) return;
      root.innerHTML = top("Error") + `<main class="page">${failBox(e)}</main>`;
      bindRetry(tick);
    }
    if (gen !== tickGen) return;
    try { root.scrollTop = 0; window.scrollTo(0, 0); } catch (e) {}
  }

  function paintTabbar() {
    const n = (state.boot && state.boot.nav) || {};
    const item = (tab, href, label, icon) =>
      `<a data-tab="${tab}" href="#${href}">${icon}${esc(label)}</a>`;
    const home = svg('<path d="M4 10.5 12 4l8 6.5V20a1 1 0 0 1-1 1h-5v-6H10v6H5a1 1 0 0 1-1-1v-9.5z"/>');
    const stock = svg('<path d="M4 7h16v12H4zM4 7l2-3h12l2 3M9 11h6"/>');
    const truck = svg('<path d="M3 7h11v10H3zM14 10h4l3 3v4h-7V10zM6 20a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zm11 0a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z"/>');
    const more = svg('<circle cx="6" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="18" cy="12" r="1.5"/>');
    navEl.innerHTML = [
      n.home ? item("home", "/", "Home", home) : "<span></span>",
      n.stock ? item("stock", "/stock", "Stock", stock) : "<span></span>",
      n.scan ? `<a class="scan-fab" data-tab="scan" href="#/scan">Scan</a>` : "<span></span>",
      n.dispatches ? item("dispatch", "/dispatches", "Dispatch", truck) : "<span></span>",
      item("more", "/more", "More", more),
    ].join("");
  }

  document.addEventListener("click", (e) => {
    const back = e.target.closest("[data-back]");
    if (back) {
      e.preventDefault();
      goBack(back.getAttribute("data-fallback") || undefined);
      return;
    }
    const a = e.target.closest("a[href^='#']");
    if (!a) return;
    const href = a.getAttribute("href");
    if (!href || href === "#") return;
    e.preventDefault();
    const path = normalizePath(href.replace(/^#/, ""));
    if (a.closest("#tabbar")) { navigate(path, { root: true }); return; }
    navigate(path);
  }, true);

  function syncFromBrowser() {
    const path = route();
    if (history.state && Array.isArray(history.state.chain) && history.state.chain.length) {
      navState.stack = history.state.chain.slice();
    } else {
      let idx = -1;
      for (let i = navState.stack.length - 1; i >= 0; i--) {
        if (sameRoute(navState.stack[i], path)) { idx = i; break; }
      }
      navState.stack = idx >= 0 ? navState.stack.slice(0, idx + 1) : [path];
    }
    navState.current = path;
  }
  window.addEventListener("popstate", () => {
    if (navBusy || skipPopTick) { syncFromBrowser(); return; }
    syncFromBrowser();
    tick();
  });
  window.addEventListener("hashchange", () => {
    if (navBusy || skipPopTick) return;
    if (sameRoute(route(), navState.current)) return;
    syncFromBrowser();
    tick();
  });
  window.addEventListener("online", () => {
    if (window.KnoveraGateOffline && window.KnoveraGateOffline.pingHealth) {
      window.KnoveraGateOffline.pingHealth();
    } else {
      setNet("synced");
    }
  });
  window.addEventListener("offline", () => {
    if (!(window.KnoveraGateOffline && window.KnoveraGateOffline.pingHealth)) setNet("offline");
  });
  root.addEventListener("focusin", (e) => {
    const el = e.target;
    if (!el || !el.matches || !el.matches("input, textarea, select")) return;
    try { el.scrollIntoView({ block: "nearest", inline: "nearest" }); } catch (err) {}
  });
  function fitKeyboard() {
    const vv = window.visualViewport;
    if (!vv || !document.body.classList.contains("app")) return;
    const keyboard = (window.innerHeight - vv.height) > 120;
    document.body.style.height = keyboard ? Math.round(vv.height) + "px" : "";
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitKeyboard);
  }

  async function boot() {
    try {
      state.boot = await api("/api/mobile/bootstrap/");
    } catch (e) {
      root.innerHTML = `<main class="page"><div class="err-banner">Sign in required</div>
        <a class="btn" href="${cfg.login}">Login</a></main>`;
      return;
    }
    if (window.KnoveraGateOffline && hasNav("scan")) {
      window.KnoveraGateOffline.markSession(true);
      window.KnoveraGateOffline.startRefresh(state.boot.gate_cache_pubkey || "");
      window.KnoveraGateOffline.startNetwork(setNet, { onEvent: onGateEvent });
    }
    paintTabbar();
    const start = (!location.hash || location.hash === "#") ? "/" : route();
    navState.stack = [start];
    navState.current = start;
    history.replaceState({ knovera: true, path: start, chain: [start] }, "", location.pathname + location.search + "#" + start);
    if ("serviceWorker" in navigator) {
      const ver = cfg.asset || "3";
      navigator.serviceWorker.getRegistrations().then((regs) => {
        return Promise.all(regs.map((r) => {
          const url = (r.active && r.active.scriptURL) || "";
          if (url.indexOf("/app/sw.js") >= 0 && url.indexOf("v=" + ver) < 0) return r.unregister();
          return null;
        }));
      }).then(() => navigator.serviceWorker.register("/app/sw.js?v=" + ver, { scope: "/app/" })).catch(() => {});
    }
    tick();
  }
  boot();
})();
