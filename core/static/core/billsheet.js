/* Paints a bill onto A4 sheets: header/footer bands from the chosen format,
   body content in the middle. When the items do not fit, a new sheet is
   started and the bands repeat. The print page and the designer both call
   this, so what you arrange is what comes out of the printer. */
(function (global) {
  "use strict";

  var PAGE_W = 210, PAGE_H = 297;

  function mm(v) { return v + "mm"; }

  function num(v, dflt) {
    var n = parseFloat(v);
    return isFinite(n) ? n : dflt;
  }

  function textBox(item) {
    var d = document.createElement("div");
    d.className = "bs-el bs-text";
    d.dataset.elid = item.id || "";
    d.dataset.raw = item.text || "";
    var s = d.style;
    s.left = mm(num(item.x, 0)); s.top = mm(num(item.y, 0));
    s.width = mm(num(item.w, 40)); s.height = mm(num(item.h, 8));
    s.fontFamily = '"' + (item.font || "Arial") + '", Arial, sans-serif';
    s.fontSize = num(item.size, 10) + "pt";
    s.lineHeight = String(num(item.lh, 1.25));
    s.fontWeight = item.bold ? "700" : "400";
    s.fontStyle = item.italic ? "italic" : "normal";
    s.textDecoration = item.underline ? "underline" : "none";
    s.textAlign = item.align || "left";
    s.color = item.color || "#000000";
    d.textContent = item.text || "";
    return d;
  }

  function imageBox(item) {
    var d = document.createElement("div");
    d.className = "bs-el bs-image";
    d.dataset.elid = item.id || "";
    var s = d.style;
    s.left = mm(num(item.x, 0)); s.top = mm(num(item.y, 0));
    s.width = mm(num(item.w, 30)); s.height = mm(num(item.h, 20));
    var img = document.createElement("img");
    img.src = item.src || "";
    img.alt = "";
    img.draggable = false;
    img.style.width = (num(item.zoom, 1) * 100) + "%";
    img.style.height = "auto";
    img.style.left = num(item.ox, 0) + "%";
    img.style.top = num(item.oy, 0) + "%";
    d.appendChild(img);
    return d;
  }

  function band(format, which) {
    var wrap = document.createElement("div");
    wrap.className = "bs-band bs-band-" + which;
    wrap.dataset.band = which;
    wrap.style.height = mm(which === "header" ? format.header : format.footer);
    (format.elements || []).forEach(function (item) {
      if (item.band !== which) return;
      wrap.appendChild(item.type === "image" ? imageBox(item) : textBox(item));
    });
    return wrap;
  }

  function overflowing(node) {
    return node.scrollHeight - node.clientHeight > 1;
  }

  function makeTable(headHtml) {
    var table = document.createElement("table");
    table.className = "blines";
    table.innerHTML = headHtml + "<tbody></tbody>";
    return table;
  }

  /* opts = {mount, format:{header,footer,margin,elements}, parts:{meta,tableHead,rows,totals}} */
  function render(opts) {
    var mount = opts.mount;
    var format = opts.format;
    var parts = opts.parts || {};
    var contentW = PAGE_W - 2 * format.margin;
    var bodyH = PAGE_H - 2 * format.margin - format.header - format.footer;
    var pages = [];

    mount.innerHTML = "";

    function newPage() {
      var sheet = document.createElement("div");
      sheet.className = "bs-sheet";
      sheet.style.width = mm(PAGE_W);
      sheet.style.height = mm(PAGE_H);
      sheet.style.padding = mm(format.margin);

      var inner = document.createElement("div");
      inner.className = "bs-inner";
      inner.style.width = mm(contentW);
      inner.style.height = mm(PAGE_H - 2 * format.margin);

      var head = band(format, "header");
      var body = document.createElement("div");
      body.className = "bs-body";
      body.style.height = mm(bodyH);
      var foot = band(format, "footer");

      inner.appendChild(head);
      inner.appendChild(body);
      inner.appendChild(foot);
      sheet.appendChild(inner);
      mount.appendChild(sheet);

      var page = {sheet: sheet, head: head, body: body, foot: foot};
      pages.push(page);
      return page;
    }

    var page = newPage();
    if (parts.meta) page.body.appendChild(parts.meta.cloneNode(true));

    var table = null, tbody = null;
    var rows = parts.rows || [];
    if (rows.length || parts.tableHead) {
      table = makeTable(parts.tableHead || "");
      page.body.appendChild(table);
      tbody = table.tBodies[0];
    }

    rows.forEach(function (row) {
      var clone = row.cloneNode(true);
      tbody.appendChild(clone);
      if (!overflowing(page.body)) return;
      tbody.removeChild(clone);
      var note = document.createElement("div");
      note.className = "bs-cont";
      note.textContent = "continued …";
      page.body.appendChild(note);
      page = newPage();
      table = makeTable(parts.tableHead || "");
      page.body.appendChild(table);
      tbody = table.tBodies[0];
      tbody.appendChild(clone);
    });

    if (parts.totals) {
      var totals = parts.totals.cloneNode(true);
      page.body.appendChild(totals);
      if (overflowing(page.body)) {
        page.body.removeChild(totals);
        page = newPage();
        page.body.appendChild(totals);
      }
    }

    var count = pages.length;
    pages.forEach(function (p, i) {
      p.sheet.dataset.page = String(i + 1);
      if (i === count - 1) p.sheet.classList.add("bs-last");
      p.sheet.querySelectorAll(".bs-text").forEach(function (node) {
        var raw = node.dataset.raw || "";
        if (raw.indexOf("{{") < 0) return;
        node.textContent = raw
          .replace(/\{\{page\}\}/g, String(i + 1))
          .replace(/\{\{pages\}\}/g, String(count));
      });
    });
    return pages;
  }

  /* Reads the hidden markup Django rendered into #billParts. */
  function partsFrom(host) {
    if (!host) return {};
    var meta = host.querySelector('[data-part="meta"]');
    var table = host.querySelector('[data-part="table"]');
    var totals = host.querySelector('[data-part="totals"]');
    var head = table ? table.tHead : null;
    return {
      meta: meta,
      tableHead: head ? head.outerHTML : "",
      rows: table ? Array.prototype.slice.call(table.tBodies[0].rows) : [],
      totals: totals,
    };
  }

  global.BillSheet = {
    render: render,
    partsFrom: partsFrom,
    textBox: textBox,
    imageBox: imageBox,
    PAGE_W: PAGE_W,
    PAGE_H: PAGE_H,
  };
})(window);
