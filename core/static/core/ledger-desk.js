(function () {
  var dataEl = document.getElementById("ledgerSummaries");
  var body = document.getElementById("ledgerBody");
  var scroll = document.getElementById("ledgerScroll");
  var pane = document.getElementById("ledgerSum");
  if (!dataEl || !body || !pane) return;

  var summaries = [];
  try { summaries = JSON.parse(dataEl.textContent || "[]"); } catch (err) { summaries = []; }

  var empty = document.getElementById("ledgerEmpty");
  var full = document.getElementById("ledgerFull");
  var strip = document.getElementById("ledgerStrip");
  var live = document.getElementById("ledgerLive");
  var selected = -1;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function rows() {
    return Array.prototype.filter.call(body.querySelectorAll("tr[data-row]"), function (tr) {
      return summaries[Number(tr.getAttribute("data-row"))];
    });
  }

  function announce(msg) {
    if (live) live.textContent = msg;
  }

  function keepInView(tr) {
    if (!scroll || !tr) return;
    var head = scroll.querySelector("thead");
    var headH = head ? head.getBoundingClientRect().height : 0;
    var trBox = tr.getBoundingClientRect();
    var scBox = scroll.getBoundingClientRect();
    var topLimit = scBox.top + headH;
    if (trBox.top < topLimit) scroll.scrollTop += trBox.top - topLimit;
    else if (trBox.bottom > scBox.bottom - 2) scroll.scrollTop += trBox.bottom - scBox.bottom;
  }

  function fieldHtml(fields) {
    return (fields || []).map(function (f) {
      var wide = f[1].length > 18 || f[0] === "Narration" || f[0] === "Created" || f[0] === "Supplier" || f[0] === "Customer" || f[0] === "Supplier invoice #" || f[0] === "Ledger";
      return '<div' + (wide ? ' class="span-2"' : "") + "><dt>" + esc(f[0]) + "</dt><dd>" + esc(f[1]) + "</dd></div>";
    }).join("");
  }

  function render(summary) {
    if (!summary) {
      pane.classList.add("is-empty");
      empty.hidden = false;
      full.hidden = true;
      strip.hidden = true;
      return;
    }
    var side = summary.side === "Dr" ? "dr" : "cr";
    pane.classList.remove("is-empty");
    empty.hidden = true;
    full.hidden = false;
    strip.hidden = false;
    var blocks = "";
    if (summary.lines && summary.lines.length) {
      blocks += '<div class="ledger-group"><p class="ledger-glabel">Lines</p>';
      summary.lines.forEach(function (ln) {
        blocks += '<div class="ledger-qrow"><span>' + esc(ln.name) + '</span><span class="' + side + '">' + esc(ln.amount) + "</span></div>";
        if (ln.note) blocks += '<p class="ledger-qnote">' + esc(ln.note) + "</p>";
      });
      blocks += "</div>";
    }
    if (summary.items && summary.items.length) {
      blocks += '<div class="ledger-group"><p class="ledger-glabel">Lines</p>';
      summary.items.forEach(function (it) {
        blocks += '<div class="ledger-item"><span>' + esc(it.name) + "</span>" + (it.meta ? '<span class="meta">' + esc(it.meta) + "</span>" : "") + '<span class="' + side + '">' + esc(it.amount) + "</span></div>";
      });
      blocks += "</div>";
    }
    if (summary.bills && summary.bills.length) {
      blocks += '<div class="ledger-group"><p class="ledger-glabel">Adjusted bills</p>';
      summary.bills.forEach(function (b) {
        blocks += '<div class="ledger-qrow"><span>' + esc(b.bill) + '</span><span>' + esc(b.amount) + "</span></div>";
        blocks += '<div class="ledger-qrow"><span>Due ' + esc(b.due) + '</span><span class="' + side + '">Adj ' + esc(b.adj) + "</span></div>";
      });
      blocks += "</div>";
    }
    var open = summary.open_url
      ? '<a class="ledger-open" id="ledgerOpen" href="' + esc(summary.open_url) + '">Open voucher</a>'
      : "";
    full.innerHTML =
      '<p class="ledger-eye">' + esc(summary.type) + "</p>" +
      (summary.number ? '<h2 class="ledger-no">' + esc(summary.number) + "</h2>" : "") +
      '<div class="ledger-amtrow"><span class="ledger-hero ' + side + '">' + esc(summary.amount) + '</span><span class="ledger-chip ' + side + '">' + esc(summary.side) + "</span></div>" +
      '<dl class="ledger-defn">' + fieldHtml(summary.fields) + "</dl>" +
      blocks + open;
    strip.innerHTML =
      '<span class="ledger-eye">' + esc(summary.type) + "</span>" +
      '<span class="ledger-no">' + esc(summary.number || "") + "</span>" +
      '<span class="ledger-hero ' + side + '">' + esc(summary.amount) + "</span>" +
      '<span class="ledger-chip ' + side + '">' + esc(summary.side) + "</span>";
  }

  function selectIndex(index, focus) {
    var list = rows();
    var tr = null;
    list.forEach(function (row) {
      var i = Number(row.getAttribute("data-row"));
      var on = i === index;
      row.classList.toggle("is-selected", on);
      if (on) tr = row;
    });
    selected = tr ? index : -1;
    render(tr ? summaries[index] : null);
    if (tr) {
      keepInView(tr);
      if (focus) tr.focus({ preventScroll: true });
    }
  }

  function move(dir) {
    var list = rows();
    if (!list.length) return;
    var ids = list.map(function (tr) { return Number(tr.getAttribute("data-row")); });
    var pos = ids.indexOf(selected);
    if (pos < 0) pos = dir > 0 ? -1 : ids.length;
    pos += dir;
    if (pos < 0 || pos >= ids.length) return;
    selectIndex(ids[pos], true);
  }

  function openSelected() {
    var summary = summaries[selected];
    if (!summary) return;
    announce("Open " + (summary.number || summary.type));
    if (summary.open_url) window.location.href = summary.open_url;
  }

  body.addEventListener("click", function (e) {
    var tr = e.target.closest("tr[data-row]");
    if (!tr || !summaries[Number(tr.getAttribute("data-row"))]) return;
    selectIndex(Number(tr.getAttribute("data-row")), true);
  });

  document.addEventListener("keydown", function (e) {
    if (!document.getElementById("ledgerSum")) return;
    if (e.key === "Escape") {
      if (document.querySelector(".menu.open, .has-sub.open-sub, .lk-panel.open")) return;
      selectIndex(-1, false);
      return;
    }
    var typing = e.target.closest && e.target.closest("input, textarea, select");
    if (e.key === "/" && !typing && !document.querySelector(".lk-panel.open")) {
      e.preventDefault();
      var lk = document.getElementById("id_party_lk");
      if (lk) lk.click();
      else {
        var sel = document.getElementById("id_party");
        if (sel) sel.focus();
      }
      return;
    }
    if (typing || document.querySelector(".menu.open, .lk-panel.open")) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      move(e.key === "ArrowDown" ? 1 : -1);
      return;
    }
    if (e.key === "Enter") {
      var control = e.target.closest && e.target.closest("button, a, select");
      if (control && !(e.target.closest && e.target.closest("#ledgerBody"))) return;
      if (selected < 0) return;
      e.preventDefault();
      openSelected();
    }
  });

  window.addEventListener("resize", function () {
    var tr = body.querySelector("tr.is-selected");
    if (tr) keepInView(tr);
  });

  var last = -1;
  summaries.forEach(function (s, i) { if (s) last = i; });
  if (last >= 0) selectIndex(last, false);
})();
