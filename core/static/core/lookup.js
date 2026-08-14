/* Lookup — turns a <select> into an INTAC-style search pane.

   The <select> stays in the DOM (hidden) so the form posts as before and any
   code reading `selectedOptions[0].dataset` keeps working; picking a row sets
   the value and fires `change`.

     Lookup.attach(document.getElementById("id_party"), {
       title: "Supplier",
       placeholder: "— select supplier —",
       columns: [{key: "code", label: "Code", width: "120px"},
                 {key: "name", label: "Name"},
                 {key: "city", label: "City", cls: "muted"}],
       rows: SUPPLIERS.map(s => ({value: s.id, code: s.code, name: s.name, city: s.city})),
     });

   `rows` may be a function when the data changes while the page is open.
   Rows without `columns` fall back to the select's own options.
*/
(function (global) {
  "use strict";

  var registry = new WeakMap();
  var overlay = null;
  var current = null;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function text(value) {
    return value == null ? "" : String(value);
  }

  function buildOverlay() {
    overlay = el("div", "lk-overlay");
    overlay.innerHTML =
      '<div class="lk-panel" role="dialog" aria-modal="true" aria-labelledby="lkTitle">' +
      '  <div class="lk-head"><span id="lkTitle"></span>' +
      '    <span style="display:flex;align-items:center;gap:10px">' +
      '      <span class="lk-count"></span><button type="button" class="lk-close">Back</button></span>' +
      '  </div>' +
      '  <div class="lk-search"><input type="text" autocomplete="off" spellcheck="false"></div>' +
      '  <div class="lk-tablewrap"><table class="lk-table"><thead><tr></tr></thead><tbody></tbody></table>' +
      '    <div class="lk-empty" hidden>Nothing matches that search.</div></div>' +
      '  <div class="lk-foot"><span><kbd>↑</kbd><kbd>↓</kbd> move · <kbd>Enter</kbd> pick · ' +
      '    <kbd>Esc</kbd> back</span><span class="lk-hint"></span></div>' +
      '</div>';
    document.body.appendChild(overlay);

    overlay.querySelector(".lk-close").addEventListener("click", close);
    overlay.addEventListener("mousedown", function (e) {
      if (e.target === overlay) close();
    });
    overlay.querySelector(".lk-search input").addEventListener("input", function () {
      if (current) current.paint();
    });
    // Keys are swallowed here so the voucher's own Esc / F-key shortcuts stay quiet.
    overlay.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (!current) return;
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); current.move(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); current.move(-1); }
      else if (e.key === "PageDown") { e.preventDefault(); current.move(8); }
      else if (e.key === "PageUp") { e.preventDefault(); current.move(-8); }
      else if (e.key === "Enter") { e.preventDefault(); current.pickActive(); }
      else if (e.key === "Tab") { e.preventDefault(); }
    });
    return overlay;
  }

  function close() {
    if (!overlay) return;
    overlay.classList.remove("open");
    var inst = current;
    current = null;
    if (inst) inst.field.focus();
  }

  function Instance(select, opts) {
    this.select = select;
    this.opts = opts || {};
    this.shown = [];
    this.active = 0;

    this.field = el("button", "lk-field");
    this.field.type = "button";
    this.labelNode = el("span", "lk-label");
    this.field.appendChild(this.labelNode);
    this.field.appendChild(el("span", "lk-icon", "⌕ search"));
    select.classList.add("lk-hidden");
    select.parentNode.insertBefore(this.field, select.nextSibling);
    if (select.id) this.field.id = select.id + "_lk";

    var self = this;
    this.field.addEventListener("click", function () { self.open(); });
    this.field.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown" || e.key === "F2") {
        e.preventDefault();
        self.open();
      } else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        self.open(e.key);
      }
    });
    select.addEventListener("change", function () { self.sync(); });
    this.sync();
  }

  Instance.prototype.configure = function (opts) {
    Object.assign(this.opts, opts || {});
    this.sync();
  };

  /* Redraw the closed field from whatever the select holds right now. */
  Instance.prototype.sync = function () {
    var opt = this.select.options[this.select.selectedIndex];
    var placeholder = this.opts.placeholder || "— select —";
    var empty = !this.select.value;
    this.labelNode.textContent = empty ? placeholder : (opt ? opt.textContent.trim() : placeholder);
    this.field.classList.toggle("empty", empty);
    this.field.disabled = this.select.disabled;
  };

  Instance.prototype.columns = function () {
    return this.opts.columns && this.opts.columns.length
      ? this.opts.columns
      : [{key: "name", label: this.opts.title || "Name"}];
  };

  /* Rows come from the caller, or from the select's own options. */
  Instance.prototype.rows = function () {
    var rows = typeof this.opts.rows === "function" ? this.opts.rows() : this.opts.rows;
    if (!rows) {
      rows = [];
      Array.prototype.forEach.call(this.select.options, function (opt) {
        if (opt.value) rows.push({value: opt.value, name: opt.textContent.trim()});
      });
    }
    var blank = Array.prototype.find.call(this.select.options, function (o) { return !o.value; });
    if (blank) {
      rows = [{value: "", name: blank.textContent.trim(), _clear: true}].concat(rows);
    }
    return rows;
  };

  Instance.prototype.open = function (seed) {
    if (this.select.disabled) return;
    if (!overlay) buildOverlay();
    current = this;

    overlay.querySelector("#lkTitle").textContent = this.opts.title || "Select";
    var head = overlay.querySelector(".lk-table thead tr");
    head.innerHTML = "";
    this.columns().forEach(function (col) {
      var th = el("th", null, col.label);
      if (col.width) th.style.width = col.width;
      head.appendChild(th);
    });

    var input = overlay.querySelector(".lk-search input");
    input.placeholder = "Search " + (this.opts.searchHint || "name / code") + "…";
    input.value = seed || "";
    overlay.classList.add("open");
    this.paint();
    input.focus();
    if (seed) input.setSelectionRange(seed.length, seed.length);
  };

  Instance.prototype.paint = function () {
    var cols = this.columns();
    var terms = (overlay.querySelector(".lk-search input").value || "").toLowerCase().split(/\s+/).filter(Boolean);
    var selected = this.select.value;

    this.shown = this.rows().filter(function (row) {
      if (!terms.length) return true;
      if (row._clear) return false;
      var blob = cols.map(function (c) { return text(row[c.key]); }).join(" ");
      if (row.search) blob += " " + row.search;
      blob = blob.toLowerCase();
      return terms.every(function (t) { return blob.indexOf(t) !== -1; });
    });

    var body = overlay.querySelector(".lk-table tbody");
    var self = this;
    body.innerHTML = "";
    this.active = 0;
    this.shown.forEach(function (row, i) {
      if (String(row.value) === String(selected)) self.active = i;
      var tr = el("tr");
      if (row._clear) tr.className = "clear";
      cols.forEach(function (col) {
        tr.appendChild(el("td", col.cls || null, text(row[col.key])));
      });
      tr.addEventListener("mousemove", function () { self.setActive(i); });
      tr.addEventListener("click", function () { self.pick(row); });
      body.appendChild(tr);
    });

    overlay.querySelector(".lk-empty").hidden = this.shown.length > 0;
    overlay.querySelector(".lk-count").textContent =
      this.shown.length + (terms.length ? " match" + (this.shown.length === 1 ? "" : "es") : " row" + (this.shown.length === 1 ? "" : "s"));
    overlay.querySelector(".lk-hint").textContent = this.opts.hint || "";
    this.setActive(this.active, true);
  };

  Instance.prototype.setActive = function (i, scroll) {
    var rows = overlay.querySelectorAll(".lk-table tbody tr");
    if (!rows.length) return;
    this.active = Math.max(0, Math.min(i, rows.length - 1));
    for (var n = 0; n < rows.length; n++) rows[n].classList.toggle("on", n === this.active);
    if (scroll) rows[this.active].scrollIntoView({block: "nearest"});
  };

  Instance.prototype.move = function (step) {
    this.setActive(this.active + step, true);
  };

  Instance.prototype.pickActive = function () {
    if (this.shown[this.active]) this.pick(this.shown[this.active]);
  };

  Instance.prototype.pick = function (row) {
    this.select.value = text(row.value);
    close();
    this.sync();
    this.select.dispatchEvent(new Event("change", {bubbles: true}));
  };

  global.Lookup = {
    attach: function (select, opts) {
      if (!select) return null;
      var inst = registry.get(select);
      if (inst) { inst.configure(opts); return inst; }
      inst = new Instance(select, opts);
      registry.set(select, inst);
      return inst;
    },
    /* Call after setting select.value from code so the closed field follows. */
    sync: function (select) {
      var inst = select && registry.get(select);
      if (inst) inst.sync();
    },
    focus: function (select) {
      var inst = select && registry.get(select);
      if (inst) inst.field.focus();
      else if (select) select.focus();
    },
    open: function (select) {
      var inst = select && registry.get(select);
      if (inst) inst.open();
    },
    close: close,
  };
})(window);
