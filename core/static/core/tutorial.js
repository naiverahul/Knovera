(function () {
  var DONE = "knoveraTutorialDone";
  var COOKIE = "knovera_tutorial";

  function setOn() {
    document.cookie = COOKIE + "=1; Path=/; SameSite=Lax";
  }

  function clearPractice() {
    document.cookie = COOKIE + "=; Path=/; Max-Age=0; SameSite=Lax";
    try { sessionStorage.removeItem("knoveraTutorial"); } catch (e) {}
  }

  function markDone() {
    try { sessionStorage.setItem(DONE, "1"); } catch (e) {}
    clearPractice();
  }

  var card = document.getElementById("tutorialWelcome");
  if (card) {
    var done = false;
    try { done = sessionStorage.getItem(DONE) === "1"; } catch (e) {}
    if (!done) card.hidden = false;
    document.getElementById("tutorialStart").addEventListener("click", function () {
      setOn();
      location.href = card.getAttribute("data-start");
    });
    document.getElementById("tutorialExit").addEventListener("click", function () {
      markDone();
      card.hidden = true;
    });
  }

  document.querySelectorAll("[data-tutorial-start]").forEach(function (link) {
    link.addEventListener("click", function (ev) {
      ev.preventDefault();
      setOn();
      location.href = link.href;
    });
  });

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("[data-tutorial-exit]");
    if (!btn) return;
    markDone();
    var home = btn.getAttribute("data-home");
    if (home) location.href = home;
  });

  var phase = document.getElementById("tutorialPhase");
  if (!phase || !cookieOn()) return;

  var page = phase.getAttribute("data-page");
  var style = document.createElement("style");
  style.textContent = "#tutorialCoach{position:fixed;left:0;right:0;bottom:0;z-index:40;display:flex;gap:12px;align-items:center;padding:12px 16px;background:#111;color:#fff}"
    + "#tutorialCoach p{margin:0;flex:1}"
    + "#tutorialCoach button{font-size:1rem;padding:8px 14px}"
    + ".tutorial-hot{outline:3px solid #e6b800;outline-offset:2px}"
    + "#tutorialPreview{max-width:640px;margin:12px 0;padding:12px;border:1px solid var(--border)}";
  document.head.appendChild(style);

  var bar = document.createElement("div");
  bar.id = "tutorialCoach";
  bar.innerHTML = '<p id="tutorialCoachText"></p><button type="button" id="tutorialCoachNext">Next</button>'
    + '<button type="button" data-tutorial-exit>Exit</button>';
  bar.querySelector("[data-tutorial-exit]").setAttribute("data-home", phase.getAttribute("data-home"));
  document.body.appendChild(bar);
  var text = document.getElementById("tutorialCoachText");
  var nextBtn = document.getElementById("tutorialCoachNext");
  var steps = [];
  var index = 0;
  var hot = null;

  function cookieOn() {
    return document.cookie.split("; ").indexOf("knovera_tutorial=1") !== -1;
  }

  function readStore() {
    try { return JSON.parse(sessionStorage.getItem("knoveraTutorial") || "{}"); }
    catch (e) { return {}; }
  }

  function writeStore(obj) {
    sessionStorage.setItem("knoveraTutorial", JSON.stringify(obj));
  }

  var passed = false;
  var RULES = {
    customer: {name: "tutorial customer", state: "27", key: "customers", label: "Tutorial Customer"},
    supplier: {name: "tutorial supplier", state: null, key: "suppliers", label: "Tutorial Supplier"},
    product: {name: "tutorial fg", unit: "KG", key: "products", label: "Tutorial FG"},
    packing: {name: "tutorial reel", code: "tutorial-reel", key: "packing", label: "Tutorial reel"}
  };

  function rule() {
    var step = steps[index];
    var id = (step && step.check) || phase.getAttribute("data-role");
    return RULES[id] || RULES.customer;
  }

  function show(step) {
    if (hot) hot.classList.remove("tutorial-hot");
    hot = step.target ? document.querySelector(step.target) : null;
    if (hot) {
      hot.classList.add("tutorial-hot");
      hot.scrollIntoView({block: "nearest"});
    }
    text.textContent = step.text;
    nextBtn.hidden = !!step.check || (step.need === "prices" && phase.getAttribute("data-prices-open") !== "1");
    nextBtn.textContent = "Next";
    if (step.check) fillSample();
  }

  function fillSample() {
    var spec = rule();
    var name = document.getElementById("id_name");
    var state = document.getElementById("id_state_code");
    var code = document.getElementById("id_code");
    if (name && !name.value.trim()) name.value = spec.label;
    if (spec.state && state && !state.value.trim()) state.value = spec.state;
    if (spec.code && code && !code.value.trim()) code.value = spec.code;
    if (spec.unit) selectUnit(spec.unit);
  }

  function selectUnit(code) {
    var unit = document.getElementById("id_unit");
    if (!unit) return;
    var want = code.toUpperCase();
    for (var i = 0; i < unit.options.length; i++) {
      var token = unit.options[i].textContent.split("—")[0].trim().toUpperCase();
      if (token === want) {
        unit.selectedIndex = i;
        return;
      }
    }
  }

  function unitCode() {
    var unit = document.getElementById("id_unit");
    if (!unit || !unit.selectedOptions.length) return "";
    return unit.selectedOptions[0].textContent.split("—")[0].trim().toUpperCase();
  }

  function practiceSave() {
    var spec = rule();
    var nameEl = document.getElementById("id_name");
    var stateEl = document.getElementById("id_state_code");
    var name = nameEl ? nameEl.value.trim().replace(/\s+/g, " ") : "";
    var state = stateEl ? stateEl.value.trim() : "";
    if (name.toLowerCase() !== spec.name || (spec.state && state !== spec.state) || (spec.unit && unitCode() !== spec.unit)) {
      text.textContent = spec.unit
        ? "Name must be " + spec.label + " and unit must be " + spec.unit + "."
        : (spec.state
          ? "Name must be " + spec.label + " and state code must be " + spec.state + "."
          : "Name must be " + spec.label + ".");
      return;
    }
    var store = readStore();
    var row = {name: spec.label};
    if (spec.state) row.state = spec.state;
    if (spec.unit) row.unit = spec.unit;
    if (spec.code) row.code = spec.code;
    if (spec.key === "products") store.products = [row, {name: "Tutorial RM"}];
    else store[spec.key] = [row];
    writeStore(store);
    text.textContent = "Practice save — nothing stored.";
    passed = true;
    if (phase.getAttribute("data-next")) {
      nextBtn.hidden = false;
      nextBtn.textContent = "Next";
    } else {
      nextBtn.hidden = true;
    }
  }

  function practiceDelete() {
    var spec = rule();
    var store = readStore();
    store[spec.key] = [];
    writeStore(store);
    text.textContent = "Practice " + phase.getAttribute("data-role") + " dropped. Nothing stored.";
  }

  function showPreview() {
    var nameEl = document.getElementById("id_name");
    var stateEl = document.getElementById("id_state_code");
    var box = document.getElementById("tutorialPreview");
    if (!box) {
      box = document.createElement("div");
      box.id = "tutorialPreview";
      var form = document.getElementById("partyForm");
      (form || document.body).insertAdjacentElement("afterend", box);
    }
    box.textContent = "Practice print — " + ((nameEl && nameEl.value) || rule().label)
      + (stateEl && stateEl.value ? ", state " + stateEl.value : "")
      + ". Nothing stored.";
  }

  function paintList() {
    var role = phase.getAttribute("data-role");
    if (role === "product") paintProducts();
    else if (role === "packing") paintPacking();
    else paintParties();
  }

  function paintParties() {
    var grid = document.getElementById("partyGrid");
    if (!grid) return;
    var store = readStore();
    var key = roleKey();
    (store[key] || []).forEach(function (c) {
      if (!c || !c.name) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, c.name);
      addCell(tr, "Practice");
      addCell(tr, "Practice save — nothing stored");
      tr.appendChild(document.createElement("td"));
      tr.appendChild(document.createElement("td"));
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintProducts() {
    var grid = document.getElementById("prodGrid");
    if (!grid) return;
    var store = readStore();
    (store.products || []).forEach(function (c) {
      if (!c || !c.name) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "—");
      addCell(tr, c.name);
      addCell(tr, c.unit || "—");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPacking() {
    var grid = document.getElementById("packGrid");
    if (!grid) return;
    var store = readStore();
    (store.packing || []).forEach(function (c) {
      if (!c || !c.name) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, c.code || "Practice");
      addCell(tr, c.name);
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function roleKey() {
    return phase.getAttribute("data-role") === "supplier" ? "suppliers" : "customers";
  }

  function addCell(tr, value) {
    var td = document.createElement("td");
    td.textContent = value;
    tr.appendChild(td);
  }

  function ensurePrices() {
    if (document.getElementById("productPrices") || !document.getElementById("productForm")) return;
    var exit = document.querySelector(".ibar.exit");
    if (!exit) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ibar";
    btn.id = "productPrices";
    btn.textContent = "Prices";
    exit.parentNode.insertBefore(btn, exit);
  }

  function showPriceNote() {
    var box = document.getElementById("tutorialPreview");
    if (!box) {
      box = document.createElement("div");
      box.id = "tutorialPreview";
      document.getElementById("productForm").insertAdjacentElement("afterend", box);
    }
    box.textContent = "Purchase price history. No price added. Nothing stored.";
  }

  function armForm() {
    var form = document.getElementById("partyForm") || document.getElementById("productForm") || document.getElementById("packForm");
    if (form) {
      form.removeAttribute("action");
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        practiceSave();
      }, true);
    }
    var del = document.getElementById("partyDeleteForm") || document.getElementById("productDeleteForm") || document.getElementById("packDeleteForm");
    if (del) del.removeAttribute("action");
    ensurePrices();
    document.addEventListener("click", function (ev) {
      var print = ev.target.closest(".ibar.print");
      if (print) {
        ev.preventDefault();
        ev.stopPropagation();
        showPreview();
      }
      if (ev.target.closest("#productPrices")) {
        ev.preventDefault();
        ev.stopPropagation();
        showPriceNote();
        phase.setAttribute("data-prices-open", "1");
        if (steps[index] && steps[index].need === "prices") nextBtn.hidden = false;
      }
      if (ev.target.closest("#btnPartyDelete") || ev.target.closest("#btnProductDelete") || ev.target.closest("#btnPackDelete")) {
        ev.preventDefault();
        ev.stopPropagation();
        practiceDelete();
      }
    }, true);
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "F5") {
        ev.preventDefault();
        practiceSave();
      }
      if (ev.key === "F4") {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        practiceDelete();
      }
    }, true);
  }

  function armPackingList() {
    document.querySelectorAll("#packGrid form, #packReceive").forEach(function (form) {
      form.removeAttribute("action");
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (form.id === "packReceive") {
          text.textContent = "Opening stock is not part of this practice. Nothing stored.";
          return;
        }
        practiceDelete();
      }, true);
    });
    document.addEventListener("click", function (ev) {
      var btn = ev.target.closest("#packGrid button, #packReceive button");
      if (!btn) return;
      ev.preventDefault();
      ev.stopPropagation();
      var form = btn.form;
      if (form && form.id === "packReceive") {
        text.textContent = "Opening stock is not part of this practice. Nothing stored.";
        return;
      }
      practiceDelete();
    }, true);
  }

  paintList();
  if (page === "form") armForm();
  if (page === "list" && phase.getAttribute("data-role") === "packing") armPackingList();

  fetch(phase.getAttribute("data-steps"))
    .then(function (r) { return r.json(); })
    .then(function (data) {
      steps = (data.pages && data.pages[page]) || [];
      if (!steps.length) return;
      show(steps[0]);
      nextBtn.addEventListener("click", function () {
        if (passed && phase.getAttribute("data-next")) {
          location.href = phase.getAttribute("data-next");
          return;
        }
        var step = steps[index];
        if (step && step.go) {
          location.href = phase.getAttribute("data-" + step.go);
          return;
        }
        index += 1;
        if (index >= steps.length) index = steps.length - 1;
        show(steps[index]);
      });
    });
})();
