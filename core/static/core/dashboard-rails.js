(function () {
  const body = document.body;
  const shell = document.getElementById("dashShell");
  const dashLeft = document.getElementById("dashLeft");
  const right = document.getElementById("dashActivity");
  const splitter = document.querySelector(".dash-splitter");
  const activityToggle = document.getElementById("dashActivityToggle");
  const activityLaunch = document.getElementById("activityLaunch");
  const panel = document.getElementById("aiPanel");
  const aiSplitter = document.getElementById("aiSplitter");
  const workspace = document.querySelector(".workspace");
  const launch = document.getElementById("aiLaunch");
  const closeBtn = document.getElementById("aiClose");
  const layer = document.getElementById("morphLayer");
  const thread = document.getElementById("aiThread");
  const composer = document.getElementById("aiComposer");
  const input = document.getElementById("aiInput");
  if (!shell || !right || !splitter || !activityToggle || !activityLaunch) return;

  const WKEY = "stockflow-dash-right-w";
  const OPEN_KEY = "stockflow-dash-activity-open";
  const AI_WKEY = "stockflow-ai-panel-w";
  const MIN = 280;
  const MAX_RATIO = 0.72;
  const DURATION = 1400;
  const MIX_MS = 820;
  const FLY_MS = 640;
  const STAR_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 3l1.5 4.5L18 9l-4.5 1.5L12 15l-1.5-4.5L6 9l4.5-1.5L12 3z"/>' +
    '<path d="M5 16l.8 2.2L8 19l-2.2.8L5 22l-.8-2.2L2 19l2.2-.8L5 16z"/>' +
    "</svg>";

  let dragging = false;
  let aiDragging = false;
  let activityOpen = false;
  let aiOpen = false;
  let aiBusy = false;
  let savedScroll = 0;

  const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const lsGet = (k) => { try { return localStorage.getItem(k); } catch (_) { return null; } };
  const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (_) {} };

  function clamp(w) {
    const max = Math.max(MIN, shell.clientWidth * MAX_RATIO);
    return Math.min(max, Math.max(MIN, w));
  }

  function setWidth(px) {
    if (!activityOpen) return;
    const w = clamp(px);
    right.style.width = w + "px";
    right.style.setProperty("--dash-right-w", w + "px");
    splitter.setAttribute("aria-valuenow", String(Math.round(w)));
    splitter.setAttribute("aria-valuemax", String(Math.round(shell.clientWidth * MAX_RATIO)));
    lsSet(WKEY, String(w));
  }

  function aiClamp(w) {
    const hostW = (workspace && workspace.clientWidth) || window.innerWidth;
    const max = Math.max(MIN, hostW * MAX_RATIO);
    return Math.min(max, Math.max(MIN, w));
  }

  function setAiWidth(px) {
    const w = aiClamp(px);
    document.documentElement.style.setProperty("--ai-panel-w", w + "px");
    if (aiSplitter) {
      aiSplitter.setAttribute("aria-valuenow", String(Math.round(w)));
      const hostW = (workspace && workspace.clientWidth) || window.innerWidth;
      aiSplitter.setAttribute("aria-valuemax", String(Math.round(hostW * MAX_RATIO)));
    }
    lsSet(AI_WKEY, String(w));
  }

  function setActivityOpen(next) {
    activityOpen = next;
    shell.classList.toggle("activity-hidden", !next);
    activityLaunch.setAttribute("aria-expanded", next ? "true" : "false");
    activityToggle.setAttribute("aria-expanded", next ? "true" : "false");
    right.setAttribute("aria-hidden", next ? "false" : "true");
    if (next) {
      right.removeAttribute("hidden");
      const saved = lsGet(WKEY);
      setWidth(saved ? Number(saved) : 360);
    } else {
      right.setAttribute("hidden", "");
    }
    lsSet(OPEN_KEY, next ? "1" : "0");
  }

  function ctx() {
    const el = document.getElementById("aiDashContext");
    if (!el) return {};
    try { return JSON.parse(el.textContent || "{}"); } catch (_) { return {}; }
  }

  function inr(n) {
    const x = Number(n);
    if (!Number.isFinite(x)) return "—";
    return "₹" + x.toLocaleString("en-IN", { maximumFractionDigits: 0 });
  }

  function replyFor(text) {
    const t = (text || "").toLowerCase();
    const d = ctx();
    if (t.includes("low-stock") || t.includes("threshold") || t.includes("below") || t.includes("low stock")) {
      const rows = d.low_stock || [];
      const thr = d.low_threshold;
      if (!thr) return "Low-stock alerts are off. Set a threshold in Company Information.";
      if (!rows.length) return "No SKU is below the low-stock threshold of " + thr + " right now.";
      const list = rows.map((r) => r.code + " — " + r.on_hand + " on hand").join("; ");
      return "Below threshold " + thr + ": " + list + ". Prefer purchase or production before the next dispatch wave.";
    }
    if (t.includes("receivable") || t.includes("payable")) {
      const top = (d.top_customers || []).slice(0, 3)
        .map((c) => (c.name || "Party") + " " + inr(c.total)).join("; ");
      let msg = "Receivables " + inr(d.receivables) + ", payables " + inr(d.payables) + ".";
      if (Number(d.receivables) > Number(d.payables)) msg += " Net tilts to collections.";
      if (top) msg += " Top customers: " + top + ".";
      return msg;
    }
    if (t.includes("queue") || t.includes("slip") || t.includes("gate") || t.includes("unbill") || t.includes("challan")) {
      const gate = d.pending_slips || 0;
      const bill = d.unbilled_slips || 0;
      const books = d.pending_bookings || 0;
      let order = "Clear gate first so stock movement is sealed, then bill the gated challans.";
      if (!gate && bill) order = "Gate queue is empty. Bill the unbilled challans next.";
      if (!gate && !bill) order = "Gate and bill queues are clear.";
      return gate + " slip(s) awaiting gate, " + bill + " awaiting bill, " + books + " booking(s) open. " + order;
    }
    if (t.includes("production") || t.includes("today") || t.includes("stock value") || t.includes("backup")) {
      const age = d.backup_age_h;
      const backup = age == null ? "no verified backup on record" : ("last verified backup " + age + " h ago");
      return "Today: " + (d.prod_kg || 0) + " kg production (" + (d.prod_units || 0) + " units), " +
        (d.dispatches_today || 0) + " gated dispatches. Stock value (sale rate) " + inr(d.stock_value) +
        ". " + backup + ".";
    }
    return "I can help with low stock, receivables vs payables, the gate/bill queue, or today’s production using numbers on this dashboard.";
  }

  function addMsg(role, text) {
    const div = document.createElement("div");
    div.className = "ai-msg " + role;
    const meta = document.createElement("span");
    meta.className = "msg-meta";
    meta.textContent = role === "user" ? "You" : "Assistant";
    const p = document.createElement("p");
    p.textContent = text;
    div.appendChild(meta);
    div.appendChild(p);
    thread.appendChild(div);
    thread.scrollTop = thread.scrollHeight;
  }

  function sendText(text) {
    const msg = (text || "").trim();
    if (!msg || !thread) return;
    addMsg("user", msg);
    if (input) input.value = "";
    const pending = document.createElement("div");
    pending.className = "ai-msg bot";
    pending.dataset.pending = "1";
    pending.innerHTML = '<span class="msg-meta">Assistant</span><p>…</p>';
    thread.appendChild(pending);
    thread.scrollTop = thread.scrollHeight;
    const ask = window.StockflowChat && window.StockflowChat.ask;
    if (!ask) {
      pending.querySelector("p").textContent = replyFor(msg);
      return;
    }
    ask(msg).then((data) => {
      pending.querySelector("p").textContent = (data && data.answer) || "";
    }).catch((err) => {
      pending.querySelector("p").textContent = (err && err.message) || "Could not answer.";
    });
  }

  function pickSources() {
    return Array.from(document.querySelectorAll(".toolbar .tbtn[data-morph-src]")).filter((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 8 && r.height > 8;
    });
  }

  function makeClone(el) {
    const r = el.getBoundingClientRect();
    const clone = el.cloneNode(true);
    clone.removeAttribute("data-morph-src");
    clone.removeAttribute("id");
    clone.setAttribute("aria-hidden", "true");
    clone.classList.add("morph-clone");
    clone.querySelectorAll("[id]").forEach((n) => n.removeAttribute("id"));
    Object.assign(clone.style, {
      left: r.left + "px",
      top: r.top + "px",
      width: r.width + "px",
      height: r.height + "px",
      boxSizing: "border-box",
      overflow: "hidden",
      background: "var(--bg)",
      borderRadius: "var(--radius-sm)"
    });
    return { clone, rect: r, el };
  }

  function mergePoint() {
    const toolbar = document.querySelector(".toolbar");
    const tr = toolbar.getBoundingClientRect();
    return { x: tr.left + tr.width / 2, y: tr.top + tr.height / 2 };
  }

  function varAiInset() {
    return Math.min(380, window.innerWidth * 0.92) - 30;
  }

  function avatarDest() {
    const avatar = document.getElementById("aiAvatar");
    const r = avatar.getBoundingClientRect();
    if (r.width > 4) {
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, s: r.width / 44 };
    }
    const pr = panel.getBoundingClientRect();
    const rightEdge = pr.width > 8 ? pr.left + 14 + 16 : window.innerWidth - varAiInset();
    return { x: rightEdge, y: pr.top + 26, s: 32 / 44 };
  }

  async function runOpenMorph() {
    if (!layer) return;
    layer.innerHTML = "";
    if (reduceMotion()) return;

    const sources = pickSources();
    const clones = sources.map((el) => makeClone(el));
    const merge = mergePoint();

    clones.forEach(({ clone, el }) => {
      layer.appendChild(clone);
      el.classList.add("morph-source-hidden");
    });

    const orb = document.createElement("div");
    orb.className = "morph-ai-orb";
    orb.innerHTML = STAR_SVG;
    orb.setAttribute("aria-hidden", "true");
    Object.assign(orb.style, {
      left: merge.x - 22 + "px",
      top: merge.y - 22 + "px",
      opacity: "0"
    });
    layer.appendChild(orb);

    const mixAnims = clones.map(({ clone, rect }, i) => {
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const angle = (i / Math.max(1, clones.length)) * Math.PI * 2 + 0.35;
      const swirl = 36 + (i % 4) * 10;
      const midX = (merge.x - cx) * 0.42 + Math.cos(angle) * swirl;
      const midY = (merge.y - cy) * 0.38 + Math.sin(angle) * swirl - 14;
      const endX = merge.x - cx;
      const endY = merge.y - cy;
      const spin = i % 2 === 0 ? 28 : -28;
      return clone.animate(
        [
          { transform: "translate(0px, 0px) scale(1) rotate(0deg)", opacity: 1, filter: "blur(0px)" },
          {
            transform: "translate(" + midX + "px, " + midY + "px) scale(0.78) rotate(" + spin + "deg)",
            opacity: 0.88,
            filter: "blur(0.2px)",
            offset: 0.42
          },
          {
            transform: "translate(" + endX + "px, " + endY + "px) scale(0.12) rotate(" + (spin * 1.6) + "deg)",
            opacity: 0,
            filter: "blur(1.2px)"
          }
        ],
        {
          duration: MIX_MS,
          delay: i * 28,
          easing: "cubic-bezier(0.32, 0.72, 0, 1)",
          fill: "forwards"
        }
      ).finished;
    });

    await new Promise((r) => window.setTimeout(r, Math.round(MIX_MS * 0.38)));

    const orbIn = orb.animate(
      [
        { opacity: 0, transform: "scale(0.15) rotate(-40deg)" },
        { opacity: 1, transform: "scale(1.12) rotate(6deg)", offset: 0.58 },
        { opacity: 1, transform: "scale(1) rotate(0deg)" }
      ],
      {
        duration: Math.round(MIX_MS * 0.68),
        easing: "cubic-bezier(0.22, 0.82, 0.18, 1)",
        fill: "forwards"
      }
    ).finished;

    await Promise.all([...mixAnims, orbIn]);

    const dest = avatarDest();
    const dx = dest.x - merge.x;
    const dy = dest.y - merge.y;
    const arcY = Math.min(-28, dy * 0.35 - 22);

    await orb.animate(
      [
        { transform: "translate(0px, 0px) scale(1)", opacity: 1 },
        {
          transform: "translate(" + (dx * 0.55) + "px, " + arcY + "px) scale(1.06)",
          opacity: 1,
          offset: 0.48
        },
        {
          transform: "translate(" + dx + "px, " + dy + "px) scale(" + dest.s + ")",
          opacity: 0.2
        }
      ],
      {
        duration: FLY_MS,
        easing: "cubic-bezier(0.32, 0.72, 0, 1)",
        fill: "forwards"
      }
    ).finished;

    clones.forEach(({ el }) => el.classList.remove("morph-source-hidden"));
    layer.innerHTML = "";
  }

  function setAiOpen(next) {
    aiOpen = next;
    if (launch) launch.setAttribute("aria-expanded", next ? "true" : "false");
    if (panel) panel.setAttribute("aria-hidden", next ? "false" : "true");
    body.classList.toggle("ai-open", next);
  }

  async function openAI() {
    if (aiBusy || aiOpen) return;
    aiBusy = true;
    savedScroll = dashLeft ? dashLeft.scrollTop : 0;
    body.classList.add("ai-animating", "ai-opening");
    body.classList.remove("ai-closing", "ai-reveal");
    setAiOpen(true);
    if (panel) void panel.offsetWidth;
    const morph = runOpenMorph();
    window.setTimeout(
      () => body.classList.add("ai-reveal"),
      reduceMotion() ? 0 : MIX_MS + Math.round(FLY_MS * 0.4)
    );
    await morph;
    body.classList.remove("ai-animating", "ai-opening");
    body.classList.add("ai-reveal");
    if (dashLeft) dashLeft.scrollTop = savedScroll;
    if (input) input.focus({ preventScroll: true });
    aiBusy = false;
  }

  async function closeAI() {
    if (aiBusy || !aiOpen) return;
    aiBusy = true;
    savedScroll = dashLeft ? dashLeft.scrollTop : 0;
    body.classList.add("ai-animating", "ai-closing");
    body.classList.remove("ai-opening", "ai-reveal");
    await new Promise((r) => window.setTimeout(r, reduceMotion() ? 0 : 140));
    setAiOpen(false);
    if (panel) void panel.offsetWidth;
    await new Promise((r) => window.setTimeout(r, reduceMotion() ? 0 : Math.round(DURATION * 0.55)));
    body.classList.remove("ai-animating", "ai-closing");
    if (dashLeft) dashLeft.scrollTop = savedScroll;
    if (launch) launch.focus({ preventScroll: true });
    aiBusy = false;
  }

  activityLaunch.addEventListener("click", () => setActivityOpen(!activityOpen));
  activityToggle.addEventListener("click", () => setActivityOpen(false));
  if (lsGet(OPEN_KEY) === "1") setActivityOpen(true);
  const savedAiW = lsGet(AI_WKEY);
  if (savedAiW) setAiWidth(Number(savedAiW));

  if (launch) launch.addEventListener("click", () => { if (aiOpen) closeAI(); else openAI(); });
  if (closeBtn) closeBtn.addEventListener("click", () => closeAI());

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || aiBusy) return;
    if (aiOpen) { e.preventDefault(); closeAI(); return; }
    if (activityOpen) {
      e.preventDefault();
      setActivityOpen(false);
      activityLaunch.focus({ preventScroll: true });
    }
  });

  if (composer) {
    composer.addEventListener("submit", (e) => { e.preventDefault(); sendText(input && input.value); });
  }
  if (input) {
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText(input.value); }
    });
  }
  document.querySelectorAll(".ai-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (!aiOpen) return;
      sendText(chip.getAttribute("data-prompt") || chip.textContent);
    });
  });

  window.addEventListener("resize", () => {
    if (activityOpen) setWidth(right.offsetWidth);
    if (aiOpen && panel) setAiWidth(panel.offsetWidth);
  });

  splitter.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || !activityOpen) return;
    e.preventDefault();
    dragging = true;
    splitter.classList.add("is-dragging");
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  });
  if (aiSplitter) {
    aiSplitter.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || !aiOpen || aiBusy) return;
      e.preventDefault();
      aiDragging = true;
      aiSplitter.classList.add("is-dragging");
      body.classList.add("ai-resizing");
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
    });
    aiSplitter.addEventListener("keydown", (e) => {
      if (!aiOpen) return;
      const step = e.shiftKey ? 48 : 12;
      const w = panel.offsetWidth;
      if (e.key === "ArrowLeft") { e.preventDefault(); setAiWidth(w + step); }
      if (e.key === "ArrowRight") { e.preventDefault(); setAiWidth(w - step); }
    });
  }
  document.addEventListener("mousemove", (e) => {
    if (aiDragging && panel) {
      setAiWidth(panel.getBoundingClientRect().right - e.clientX);
      return;
    }
    if (!dragging) return;
    setWidth(shell.getBoundingClientRect().right - e.clientX);
  });
  document.addEventListener("mouseup", () => {
    if (aiDragging) {
      aiDragging = false;
      if (aiSplitter) aiSplitter.classList.remove("is-dragging");
      body.classList.remove("ai-resizing");
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    }
    if (!dragging) return;
    dragging = false;
    splitter.classList.remove("is-dragging");
    document.body.style.cursor = "";
    document.body.style.userSelect = "";
  });
  splitter.addEventListener("keydown", (e) => {
    if (!activityOpen) return;
    const step = e.shiftKey ? 48 : 12;
    const w = right.offsetWidth;
    if (e.key === "ArrowLeft") { e.preventDefault(); setWidth(w + step); }
    if (e.key === "ArrowRight") { e.preventDefault(); setWidth(w - step); }
  });
})();
