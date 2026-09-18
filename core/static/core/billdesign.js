/* Bill PDF format designer. The page you edit is the printed page: text and
   photo boxes are dragged straight onto the header and footer bands, band
   heights are dragged, and the body in the middle repaginates as you go. */
(function () {
  "use strict";

  var cfg = window.BILL_DESIGNER;
  var state = cfg.format;
  var stage = document.getElementById("sheets");
  var parts = BillSheet.partsFrom(document.getElementById("billParts"));
  var selectedId = null;
  var cropMode = false;
  var dirty = false;
  var pages = [];

  var HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];
  var $ = function (id) { return document.getElementById(id); };

  function round2(v) { return Math.round(v * 100) / 100; }
  function snap(v, free) { return free ? round2(v) : Math.round(v * 2) / 2; }
  function pxPerMm(sheet) { return sheet.getBoundingClientRect().width / BillSheet.PAGE_W; }
  function selected() {
    return state.elements.filter(function (e) { return e.id === selectedId; })[0] || null;
  }
  function newId() { return "e" + Date.now().toString(36) + Math.floor(Math.random() * 1000); }

  function markDirty() {
    dirty = true;
    $("saveState").textContent = "unsaved changes";
    $("saveState").className = "dirty";
  }

  // ------------------------------------------------------------ painting

  function paint() {
    pages = BillSheet.render({mount: stage, format: state, parts: parts});
    $("pageCount").textContent = pages.length;
    $("bodyHeight").textContent =
      round2(BillSheet.PAGE_H - 2 * state.margin - state.header - state.footer) + " mm";
    if (pages.length) decorate(pages[0]);
    for (var i = 1; i < pages.length; i++) pages[i].sheet.classList.add("bs-locked");
    syncPanel();
  }

  function decorate(page) {
    page.sheet.classList.add("bs-editing");
    [["header", page.head], ["footer", page.foot]].forEach(function (pair) {
      var which = pair[0], node = pair[1];
      node.classList.add("bs-band-edit");
      var grip = document.createElement("div");
      grip.className = "bs-grip bs-grip-" + which;
      grip.title = "Drag to change the " + which + " height";
      grip.addEventListener("pointerdown", function (ev) { startBandResize(ev, which, page); });
      node.appendChild(grip);

      var tag = document.createElement("div");
      tag.className = "bs-bandtag";
      tag.textContent = which + " · " + state[which] + " mm";
      node.appendChild(tag);
    });

    page.sheet.querySelectorAll(".bs-el").forEach(function (node) {
      var item = state.elements.filter(function (e) { return e.id === node.dataset.elid; })[0];
      if (!item) return;
      node.classList.add("bs-pick");
      node.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0 || node.isContentEditable) return;
        // Selecting repaints, so pick the drag targets up again afterwards.
        if (selectedId !== item.id) select(item.id);
        var live = liveNode(item.id);
        if (!live) return;
        if (cropMode && item.type === "image") startCrop(ev, live, item);
        else startMove(ev, live, item);
      });
      if (item.type === "text") {
        node.addEventListener("dblclick", function () { editText(node, item); });
      }
      if (item.id === selectedId) {
        node.classList.add("bs-selected");
        if (cropMode && item.type === "image") node.classList.add("bs-cropping");
        else addFrame(item);
      }
    });

    page.body.addEventListener("pointerdown", function () { select(null); });
  }

  /* Resize handles live outside the box, in a frame the box cannot clip. */
  function addFrame(item) {
    var page = pages[0];
    var host = item.band === "header" ? page.head : page.foot;
    var frame = document.createElement("div");
    frame.className = "bs-frame";
    frame.dataset.elid = item.id;
    frame.style.left = item.x + "mm";
    frame.style.top = item.y + "mm";
    frame.style.width = item.w + "mm";
    frame.style.height = item.h + "mm";
    HANDLES.forEach(function (dir) {
      var h = document.createElement("i");
      h.className = "bs-handle bs-h-" + dir;
      h.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
        var live = liveNode(item.id);
        if (live) startResize(ev, dir, live, item);
      });
      frame.appendChild(h);
    });
    host.appendChild(frame);
  }

  function liveNode(id) {
    return pages.length ? pages[0].sheet.querySelector('.bs-el[data-elid="' + id + '"]') : null;
  }

  function liveFrame(id) {
    return pages.length ? pages[0].sheet.querySelector('.bs-frame[data-elid="' + id + '"]') : null;
  }

  function select(id) {
    if (selectedId === id) return;
    selectedId = id;
    if (!id) cropMode = false;
    paint();
  }

  // ------------------------------------------------------------ dragging

  function bandUnder(page, y) {
    var h = page.head.getBoundingClientRect(), f = page.foot.getBoundingClientRect();
    if (y >= h.top && y <= h.bottom) return "header";
    if (y >= f.top && y <= f.bottom) return "footer";
    return null;
  }

  function drag(onMove, onUp) {
    function move(e) { onMove(e); }
    function up(e) {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      onUp(e);
    }
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
  }

  function startMove(ev, node, item) {
    ev.preventDefault();
    var page = pages[0];
    var k = pxPerMm(page.sheet);
    if (!k) return;
    var frame = liveFrame(item.id);
    var sx = ev.clientX, sy = ev.clientY, ox = item.x, oy = item.y;
    var last = {x: ox, y: oy};
    drag(function (e) {
      last.x = snap(ox + (e.clientX - sx) / k, e.shiftKey);
      last.y = snap(oy + (e.clientY - sy) / k, e.shiftKey);
      node.style.left = last.x + "mm";
      node.style.top = last.y + "mm";
      if (frame) { frame.style.left = last.x + "mm"; frame.style.top = last.y + "mm"; }
    }, function (e) {
      item.x = last.x;
      item.y = last.y;
      var band = bandUnder(page, e.clientY);
      if (band && band !== item.band) {
        var rect = (band === "header" ? page.head : page.foot).getBoundingClientRect();
        item.band = band;
        item.y = Math.max(0, snap((e.clientY - rect.top) / k - item.h / 2));
      }
      markDirty();
      paint();
    });
  }

  function startResize(ev, dir, node, item) {
    ev.preventDefault();
    var page = pages[0];
    var k = pxPerMm(page.sheet);
    if (!k) return;
    var frame = liveFrame(item.id);
    var sx = ev.clientX, sy = ev.clientY;
    var o = {x: item.x, y: item.y, w: item.w, h: item.h};
    var box = Object.assign({}, o);
    drag(function (e) {
      var dx = (e.clientX - sx) / k, dy = (e.clientY - sy) / k;
      var x = o.x, y = o.y, w = o.w, h = o.h;
      if (dir.indexOf("e") >= 0) w = o.w + dx;
      if (dir.indexOf("s") >= 0) h = o.h + dy;
      if (dir.indexOf("w") >= 0) { w = o.w - dx; x = o.x + dx; }
      if (dir.indexOf("n") >= 0) { h = o.h - dy; y = o.y + dy; }
      box = {
        x: snap(x, e.shiftKey), y: snap(y, e.shiftKey),
        w: Math.max(4, snap(w, e.shiftKey)), h: Math.max(4, snap(h, e.shiftKey)),
      };
      [node, frame].forEach(function (target) {
        if (!target) return;
        target.style.left = box.x + "mm"; target.style.top = box.y + "mm";
        target.style.width = box.w + "mm"; target.style.height = box.h + "mm";
      });
    }, function () {
      Object.assign(item, box);
      markDirty();
      paint();
    });
  }

  function startCrop(ev, node, item) {
    ev.preventDefault();
    var img = node.querySelector("img");
    var rect = node.getBoundingClientRect();
    var sx = ev.clientX, sy = ev.clientY, ox = item.ox, oy = item.oy;
    var last = {ox: ox, oy: oy};
    drag(function (e) {
      last.ox = round2(ox + (e.clientX - sx) / rect.width * 100);
      last.oy = round2(oy + (e.clientY - sy) / rect.height * 100);
      img.style.left = last.ox + "%";
      img.style.top = last.oy + "%";
    }, function () {
      item.ox = last.ox;
      item.oy = last.oy;
      markDirty();
      paint();
    });
  }

  function startBandResize(ev, which, page) {
    ev.preventDefault();
    ev.stopPropagation();
    var k = pxPerMm(page.sheet);
    var start = ev.clientY, origin = state[which];
    var value = origin;
    var bandNode = which === "header" ? page.head : page.foot;
    var tag = bandNode.querySelector(".bs-bandtag");
    drag(function (e) {
      var delta = (e.clientY - start) / k;
      value = Math.max(0, Math.min(120, snap(which === "header" ? origin + delta : origin - delta, e.shiftKey)));
      bandNode.style.height = value + "mm";
      var head = which === "header" ? value : state.header;
      var foot = which === "footer" ? value : state.footer;
      page.body.style.height = (BillSheet.PAGE_H - 2 * state.margin - head - foot) + "mm";
      if (tag) tag.textContent = which + " · " + value + " mm";
    }, function () {
      state[which] = value;
      $(which === "header" ? "headerMm" : "footerMm").value = value;
      markDirty();
      paint();
    });
  }

  // ------------------------------------------------------------ text edit

  function editText(node, item) {
    node.setAttribute("contenteditable", "plaintext-only");
    if (!node.isContentEditable) node.setAttribute("contenteditable", "true");
    node.classList.add("bs-editingtext");
    node.focus();
    document.execCommand("selectAll", false, null);
    function finish() {
      node.removeEventListener("blur", finish);
      node.removeAttribute("contenteditable");
      node.classList.remove("bs-editingtext");
      item.text = node.innerText.replace(/\u00a0/g, " ");
      markDirty();
      paint();
    }
    node.addEventListener("blur", finish);
    node.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.preventDefault(); node.blur(); }
      e.stopPropagation();
    });
  }

  // ------------------------------------------------------------ elements

  function addText() {
    var band = $("addBand").value;
    var item = {
      id: newId(), band: band, type: "text",
      x: 5, y: 5, w: 60, h: 10,
      text: "New text", font: "Arial", size: 11, lh: 1.25,
      bold: false, italic: false, underline: false, align: "left", color: "#000000",
    };
    state.elements.push(item);
    selectedId = item.id;
    markDirty();
    paint();
  }

  function addPhoto(file) {
    var band = $("addBand").value;
    var body = new FormData();
    body.append("file", file);
    fetch(cfg.uploadUrl, {
      method: "POST", body: body, headers: {"X-CSRFToken": cfg.csrf},
    }).then(function (r) { return r.json(); }).then(function (data) {
      if (!data.ok) { alert(data.error || "Upload failed"); return; }
      var probe = new Image();
      probe.onload = function () {
        var w = 40;
        var h = Math.max(6, round2(w * (probe.naturalHeight / probe.naturalWidth)));
        var item = {
          id: newId(), band: band, type: "image",
          x: 5, y: 4, w: w, h: h, src: data.src, zoom: 1, ox: 0, oy: 0,
        };
        state.elements.push(item);
        selectedId = item.id;
        markDirty();
        paint();
      };
      probe.src = data.src;
    }).catch(function () { alert("Upload failed."); });
  }

  function removeSelected() {
    var item = selected();
    if (!item) return;
    state.elements = state.elements.filter(function (e) { return e !== item; });
    selectedId = null;
    markDirty();
    paint();
  }

  function duplicateSelected() {
    var item = selected();
    if (!item) return;
    var copy = Object.assign({}, item, {id: newId(), x: item.x + 3, y: item.y + 3});
    state.elements.push(copy);
    selectedId = copy.id;
    markDirty();
    paint();
  }

  // ------------------------------------------------------------ panel

  function syncPanel() {
    var item = selected();
    $("noSel").style.display = item ? "none" : "block";
    $("props").style.display = item ? "block" : "none";
    $("btnCrop").classList.toggle("on", cropMode);
    if (!item) return;
    $("propKind").textContent = item.type === "image" ? "Photo box" : "Text box";
    $("propBand").value = item.band;
    ["x", "y", "w", "h"].forEach(function (key) { $("box_" + key).value = item[key]; });
    $("textProps").style.display = item.type === "text" ? "block" : "none";
    $("imgProps").style.display = item.type === "image" ? "block" : "none";
    if (item.type === "text") {
      $("txtValue").value = item.text || "";
      $("txtFont").value = item.font || "Arial";
      $("txtSize").value = item.size || 10;
      $("txtLh").value = item.lh || 1.25;
      $("txtColor").value = item.color || "#000000";
      $("txtAlign").value = item.align || "left";
      $("btnBold").classList.toggle("on", !!item.bold);
      $("btnItalic").classList.toggle("on", !!item.italic);
      $("btnUnder").classList.toggle("on", !!item.underline);
    } else {
      $("imgZoom").value = item.zoom;
      $("imgZoomVal").textContent = item.zoom + "×";
    }
  }

  function patch(changes) {
    var item = selected();
    if (!item) return;
    Object.assign(item, changes);
    markDirty();
    paint();
  }

  // ------------------------------------------------------------ save

  function save(done) {
    fetch(cfg.saveUrl, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-CSRFToken": cfg.csrf},
      body: JSON.stringify(state),
    }).then(function (r) { return r.json(); }).then(function (data) {
      if (!data.ok) { alert(data.error || "Save failed"); return; }
      dirty = false;
      $("saveState").textContent = "saved " + data.saved_at;
      $("saveState").className = "ok";
      if (done) done();
    }).catch(function () { alert("Save failed."); });
  }

  // ------------------------------------------------------------ wiring

  $("btnText").addEventListener("click", addText);
  $("photoInput").addEventListener("change", function (e) {
    if (e.target.files[0]) addPhoto(e.target.files[0]);
    e.target.value = "";
  });
  $("btnCrop").addEventListener("click", function () {
    var item = selected();
    if (!item || item.type !== "image") { alert("Pick a photo box first."); return; }
    cropMode = !cropMode;
    paint();
  });
  $("btnDelete").addEventListener("click", removeSelected);
  $("btnDuplicate").addEventListener("click", duplicateSelected);
  $("btnSave").addEventListener("click", function () { save(); });

  // The body (party block, item table, totals) is server-rendered, so the
  // GST/non-GST switch needs a save + reload to show up.
  $("nonGst").addEventListener("change", function () {
    state.non_gst = $("nonGst").checked;
    save(function () { location.reload(); });
  });

  ["headerMm", "footerMm", "marginMm"].forEach(function (id) {
    $(id).addEventListener("change", function () {
      var key = id === "headerMm" ? "header" : id === "footerMm" ? "footer" : "margin";
      state[key] = Math.max(0, parseFloat($(id).value) || 0);
      markDirty();
      paint();
    });
  });

  ["x", "y", "w", "h"].forEach(function (key) {
    $("box_" + key).addEventListener("change", function () {
      var v = parseFloat($("box_" + key).value);
      if (isFinite(v)) { var c = {}; c[key] = round2(v); patch(c); }
    });
  });
  $("propBand").addEventListener("change", function () { patch({band: $("propBand").value}); });
  $("txtValue").addEventListener("change", function () { patch({text: $("txtValue").value}); });
  $("txtFont").addEventListener("change", function () { patch({font: $("txtFont").value}); });
  $("txtSize").addEventListener("change", function () { patch({size: parseFloat($("txtSize").value) || 10}); });
  $("txtLh").addEventListener("change", function () { patch({lh: parseFloat($("txtLh").value) || 1.25}); });
  $("txtColor").addEventListener("change", function () { patch({color: $("txtColor").value}); });
  $("txtAlign").addEventListener("change", function () { patch({align: $("txtAlign").value}); });
  $("btnBold").addEventListener("click", function () { var i = selected(); if (i) patch({bold: !i.bold}); });
  $("btnItalic").addEventListener("click", function () { var i = selected(); if (i) patch({italic: !i.italic}); });
  $("btnUnder").addEventListener("click", function () { var i = selected(); if (i) patch({underline: !i.underline}); });
  $("imgZoom").addEventListener("input", function () {
    var item = selected();
    if (!item) return;
    item.zoom = parseFloat($("imgZoom").value);
    $("imgZoomVal").textContent = item.zoom + "×";
    var img = stage.querySelector('.bs-el[data-elid="' + item.id + '"] img');
    if (img) img.style.width = (item.zoom * 100) + "%";
    markDirty();
  });
  $("imgZoom").addEventListener("change", paint);
  $("imgReset").addEventListener("click", function () { patch({zoom: 1, ox: 0, oy: 0}); });

  document.querySelectorAll("[data-token]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var box = $("txtValue");
      var item = selected();
      if (!item || item.type !== "text") return;
      var pos = box.selectionStart || box.value.length;
      box.value = box.value.slice(0, pos) + btn.dataset.token + box.value.slice(pos);
      patch({text: box.value});
    });
  });

  $("zoomSel").addEventListener("change", function () {
    stage.style.zoom = $("zoomSel").value;
  });

  $("billSel").addEventListener("change", function () {
    if (dirty && !confirm("Switch sample bill and lose unsaved changes?")) return;
    var url = new URL(window.location.href);
    url.searchParams.set("bill", $("billSel").value);
    window.location.href = url.toString();
  });

  document.addEventListener("keydown", function (e) {
    if (["INPUT", "TEXTAREA", "SELECT"].indexOf(document.activeElement.tagName) >= 0) return;
    if (document.activeElement.isContentEditable) return;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") { e.preventDefault(); save(); return; }
    var item = selected();
    if (!item) return;
    var step = e.shiftKey ? 5 : 0.5;
    if (e.key === "ArrowLeft") { item.x = round2(item.x - step); }
    else if (e.key === "ArrowRight") { item.x = round2(item.x + step); }
    else if (e.key === "ArrowUp") { item.y = round2(item.y - step); }
    else if (e.key === "ArrowDown") { item.y = round2(item.y + step); }
    else if (e.key === "Delete" || e.key === "Backspace") { removeSelected(); return; }
    else if (e.key === "Escape") { select(null); return; }
    else return;
    e.preventDefault();
    markDirty();
    paint();
  });

  window.addEventListener("beforeunload", function (e) {
    if (!dirty) return;
    e.preventDefault();
    e.returnValue = "";
  });

  $("headerMm").value = state.header;
  $("footerMm").value = state.footer;
  $("marginMm").value = state.margin;
  stage.style.zoom = $("zoomSel").value;
  paint();
})();
