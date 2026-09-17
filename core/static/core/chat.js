(function () {
  function csrf() {
    const inp = document.querySelector("input[name=csrfmiddlewaretoken]");
    if (inp && inp.value) return inp.value;
    const name = window.__CSRF_COOKIE_NAME__ || "csrftoken";
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const m = document.cookie.match(new RegExp("(?:^|; )" + escaped + "=([^;]+)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  async function ask(question) {
    const r = await fetch(window.__CHAT_API_URL__ || "/chat/api/", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrf(),
      },
      body: JSON.stringify({ question: question }),
    });
    let data = {};
    try { data = await r.json(); } catch (_) { data = {}; }
    if (!r.ok || data.ok === false) {
      const err = new Error(data.error || "Could not answer.");
      err.status = r.status;
      throw err;
    }
    return data;
  }

  function typingNode() {
    const el = document.createElement("div");
    el.className = "ai-typing";
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
    el.setAttribute("aria-label", "Thinking");
    el.innerHTML =
      '<div class="ai-typing-live">' +
        '<span class="ai-typing-dots" aria-hidden="true">' +
          '<span class="ai-typing-dot"></span>' +
          '<span class="ai-typing-dot"></span>' +
          '<span class="ai-typing-dot"></span>' +
        "</span>" +
        '<span class="ai-typing-label">Thinking</span>' +
      "</div>" +
      '<div class="ai-typing-bars" aria-hidden="true"><i></i><i></i></div>';
    return el;
  }

  function mountTyping(div) {
    if (!div) return;
    div.dataset.pending = "1";
    div.setAttribute("aria-busy", "true");
    div.querySelectorAll("p, .ai-typing, .ai-md, .ai-msg-actions").forEach((n) => n.remove());
    div.appendChild(typingNode());
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function inlineMd(s) {
    let out = escapeHtml(s);
    out = out.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/__([^_]+)__/g, "<strong>$1</strong>");
    out = out.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    out = out.replace(/(^|[^_\w])_([^_\n]+)_(?!_)/g, "$1<em>$2</em>");
    return out;
  }

  function unwrapOuterFence(src) {
    const t = String(src || "").trim();
    const m = t.match(/^```(?:markdown|md)?\s*\n([\s\S]*?)\n```$/i);
    return m ? m[1].trim() : String(src || "");
  }

  function isTableSep(line) {
    return /^\s*\|?[\s:-]+\|[\s|:-]*\|?\s*$/.test(line) && /---/.test(line);
  }

  function splitRow(line) {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    return s.split("|").map((c) => c.trim());
  }

  function renderTable(headerLine, sepLine, bodyLines) {
    const heads = splitRow(headerLine);
    const seps = splitRow(sepLine);
    const aligns = seps.map((cell) => {
      const left = cell.startsWith(":");
      const right = cell.endsWith(":");
      if (left && right) return "center";
      if (right) return "right";
      return "left";
    });
    let html = '<div class="ai-table-wrap"><table class="ai-table"><thead><tr>';
    heads.forEach((h, i) => {
      const a = aligns[i] || "left";
      html += `<th style="text-align:${a}">${inlineMd(h)}</th>`;
    });
    html += "</tr></thead><tbody>";
    bodyLines.forEach((line) => {
      const cells = splitRow(line);
      html += "<tr>";
      heads.forEach((_, i) => {
        const a = aligns[i] || "left";
        html += `<td style="text-align:${a}">${inlineMd(cells[i] || "")}</td>`;
      });
      html += "</tr>";
    });
    html += "</tbody></table></div>";
    return html;
  }

  function renderMarkdown(src) {
    const text = unwrapOuterFence(src).replace(/\r\n/g, "\n");
    if (!text.trim()) return "<p></p>";
    const lines = text.split("\n");
    const parts = [];
    let i = 0;
    let para = [];
    let listType = null;
    let listItems = [];

    function flushPara() {
      if (!para.length) return;
      const joined = para.join(" ").trim();
      if (joined) parts.push(`<p>${inlineMd(joined)}</p>`);
      para = [];
    }

    function flushList() {
      if (!listType) return;
      const tag = listType === "ol" ? "ol" : "ul";
      parts.push(
        `<${tag}>` +
          listItems.map((item) => `<li>${inlineMd(item)}</li>`).join("") +
          `</${tag}>`
      );
      listType = null;
      listItems = [];
    }

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (/^```/.test(trimmed)) {
        flushPara();
        flushList();
        i += 1;
        const code = [];
        while (i < lines.length && !/^```/.test(lines[i].trim())) {
          code.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        parts.push(`<pre class="ai-code"><code>${escapeHtml(code.join("\n"))}</code></pre>`);
        continue;
      }

      if (
        trimmed.includes("|") &&
        i + 1 < lines.length &&
        isTableSep(lines[i + 1])
      ) {
        flushPara();
        flushList();
        const header = lines[i];
        const sep = lines[i + 1];
        i += 2;
        const body = [];
        while (i < lines.length && lines[i].trim().includes("|")) {
          body.push(lines[i]);
          i += 1;
        }
        parts.push(renderTable(header, sep, body));
        continue;
      }

      if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(trimmed)) {
        flushPara();
        flushList();
        parts.push("<hr>");
        i += 1;
        continue;
      }

      const heading = trimmed.match(/^(#{1,3})\s+(.+)$/);
      if (heading) {
        flushPara();
        flushList();
        const level = heading[1].length;
        parts.push(`<h${level}>${inlineMd(heading[2])}</h${level}>`);
        i += 1;
        continue;
      }

      const ul = trimmed.match(/^[-*+]\s+(.+)$/);
      if (ul) {
        flushPara();
        if (listType && listType !== "ul") flushList();
        listType = "ul";
        listItems.push(ul[1]);
        i += 1;
        continue;
      }

      const ol = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (ol) {
        flushPara();
        if (listType && listType !== "ol") flushList();
        listType = "ol";
        listItems.push(ol[1]);
        i += 1;
        continue;
      }

      if (!trimmed) {
        flushPara();
        flushList();
        i += 1;
        continue;
      }

      flushList();
      para.push(trimmed);
      i += 1;
    }

    flushPara();
    flushList();
    return parts.join("") || `<p>${inlineMd(text)}</p>`;
  }

  function copySvg() {
    return '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V4a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5"/></svg>';
  }

  function checkSvg() {
    return '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.5l3 3 6-6"/></svg>';
  }

  async function copyText(text) {
    const value = String(text || "");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  function attachCopy(actions, raw) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ai-copy";
    btn.setAttribute("aria-label", "Copy response");
    btn.innerHTML = copySvg() + "<span>Copy</span>";
    btn.addEventListener("click", async function () {
      try {
        await copyText(raw);
        btn.classList.add("is-copied");
        btn.innerHTML = checkSvg() + "<span>Copied</span>";
        window.setTimeout(function () {
          btn.classList.remove("is-copied");
          btn.innerHTML = copySvg() + "<span>Copy</span>";
        }, 1600);
      } catch (_) {
        btn.innerHTML = copySvg() + "<span>Copy failed</span>";
      }
    });
    actions.appendChild(btn);
  }

  function setBotContent(div, text, meta) {
    if (!div) return;
    const raw = String(text || "");
    div.querySelectorAll("p, .ai-typing, .ai-md, .ai-msg-actions").forEach((n) => n.remove());
    const body = document.createElement("div");
    body.className = "ai-md";
    body.innerHTML = renderMarkdown(raw);
    div.appendChild(body);
    const sources = (meta && meta.sources) || [];
    if (sources.length) {
      const src = document.createElement("p");
      src.className = "ai-source";
      src.textContent = "Source: Stockflow · " + sources.join(" · ");
      div.appendChild(src);
    }
    const actions = document.createElement("div");
    actions.className = "ai-msg-actions";
    attachCopy(actions, raw);
    div.appendChild(actions);
  }

  function finishTyping(div, text, meta) {
    if (!div) return;
    delete div.dataset.pending;
    div.removeAttribute("aria-busy");
    setBotContent(div, text, meta);
  }

  function enhanceThread(root) {
    const thread = root || document;
    thread.querySelectorAll(".ai-msg.bot").forEach((div) => {
      if (div.dataset.pending || div.querySelector(".ai-md") || div.dataset.empty) return;
      const p = div.querySelector("p");
      if (!p) return;
      const text = p.textContent || "";
      if (!text.trim()) return;
      setBotContent(div, text);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      enhanceThread(document);
    });
  } else {
    enhanceThread(document);
  }

  window.StockflowChat = {
    ask: ask,
    csrf: csrf,
    mountTyping: mountTyping,
    finishTyping: finishTyping,
    renderMarkdown: renderMarkdown,
    enhanceThread: enhanceThread,
    setBotContent: setBotContent,
  };
})();
