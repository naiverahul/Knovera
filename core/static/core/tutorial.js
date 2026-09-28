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
  var launch = document.getElementById("tutorialLaunch");
  var dot = document.getElementById("tutorialDot");
  if (card) {
    function showTut(on) {
      card.hidden = !on;
      if (launch) launch.setAttribute("aria-expanded", on ? "true" : "false");
    }
    function refreshDot() {
      if (!dot) return;
      var closed = false;
      try { closed = sessionStorage.getItem(DONE) === "1"; } catch (e) {}
      dot.hidden = closed;
    }
    showTut(false);
    refreshDot();
    if (launch) {
      launch.addEventListener("click", function (ev) {
        ev.stopPropagation();
        showTut(card.hidden);
      });
    }
    document.addEventListener("click", function (ev) {
      if (card.hidden) return;
      if (ev.target.closest("#tutorialWelcome") || ev.target.closest("#tutorialLaunch")) return;
      showTut(false);
    });
    document.getElementById("tutorialStart").addEventListener("click", function () {
      setOn();
      location.href = card.getAttribute("data-start");
    });
    document.getElementById("tutorialExit").addEventListener("click", function () {
      markDone();
      showTut(false);
      refreshDot();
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
    packing: {name: "tutorial reel", code: "tutorial-reel", key: "packing", label: "Tutorial reel"},
    bank: {name: "tutorial bank", key: "banks", label: "Tutorial Bank"},
    purchase: {
      key: "purchases", label: "Tutorial Supplier", product: "tutorial rm",
      productLabel: "Tutorial RM", qty: 25, rate: 80, amount: 2000, no: "TUT-P-1"
    },
    bill: {
      key: "bills", label: "Tutorial Customer", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 10, rate: 100, amount: 1000, no: "TUT-S-1"
    },
    service: {
      key: "serviceBills", label: "Tutorial Customer", amount: 500,
      charge: "Tutorial service"
    },
    credit: {
      key: "creditNotes", label: "Tutorial Customer", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 2, rate: 100, against: "TUT-S-1"
    },
    credit_no_inv: {
      key: "creditNoInv", label: "Tutorial Customer", amount: 100,
      saveMsg: "Practice save — nothing stored. Money only. Stock stays where it is."
    },
    dispatch: {
      key: "dispatches", label: "Tutorial Customer", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 10, packLabel: "Tutorial reel",
      packCode: "tutorial-reel", vehicle: "MH12AB1234", transport: "Self"
    },
    export: {
      key: "exportBills", label: "Tutorial Customer", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 1, rate: 100, amount: 100, supply: "EXPWP",
      supplyTypes: ["EXPWP", "EXPWOP", "DEXP"]
    },
    debit: {
      key: "debitNotes", label: "Tutorial Customer", amount: 100,
      saveMsg: "Practice save — nothing stored. Extra customer debit. No stock."
    },
    purchase_service: {
      key: "servicePurchases", label: "Tutorial Supplier", amount: 500,
      saveMsg: "Practice save — nothing stored. No stock, no inventory line."
    },
    purchase_debit: {
      key: "purchaseDebitNotes", label: "Tutorial Supplier", product: "tutorial rm",
      productLabel: "Tutorial RM", qty: 5, rate: 80, against: "TUT-P-1",
      saveMsg: "Practice save — nothing stored. A real debit note sends stock back out and reduces that purchase."
    },
    purchase_debit_no_inv: {
      key: "purchaseDebitNoInv", label: "Tutorial Supplier", amount: 100,
      saveMsg: "Practice save — nothing stored. Money only."
    },
    purchase_challan: {
      key: "purchaseChallans", label: "Tutorial Supplier", product: "tutorial rm",
      productLabel: "Tutorial RM", qty: 10,
      saveMsg: "Practice save — nothing stored. A challan is a paper. It does not create a payable and does not move stock."
    }
  };

  function rule() {
    var step = steps[index];
    var id = (step && step.check) || phase.getAttribute("data-role");
    return RULES[id] || RULES.customer;
  }

  function show(step) {
    if (step && step.target === "#dispatchMakeBill") showDispatchDetail();
    if (hot) hot.classList.remove("tutorial-hot");
    hot = step.target ? document.querySelector(step.target) : null;
    if (hot) {
      hot.classList.add("tutorial-hot");
      hot.scrollIntoView({block: "nearest"});
    }
    text.textContent = step.text;
    nextBtn.hidden = !!step.check || (step.need && phase.getAttribute("data-" + step.need + "-open") !== "1");
    nextBtn.textContent = "Next";
    if (step.check) fillSample();
  }

  function fillSample() {
    var spec = rule();
    if (spec.key === "purchases") { fillPurchase(spec); return; }
    if (spec.key === "servicePurchases" || spec.key === "purchaseDebitNoInv") { fillPurchaseService(spec); return; }
    if (spec.key === "purchaseDebitNotes") { fillPurchaseDebit(spec); return; }
    if (spec.key === "purchaseChallans") { fillPurchaseChallan(spec); return; }
    if (spec.key === "bills") { fillBill(spec); return; }
    if (spec.key === "serviceBills") { fillService(spec); return; }
    if (spec.key === "creditNotes") { fillCredit(spec); return; }
    if (spec.key === "creditNoInv" || spec.key === "debitNotes") { fillCreditNoInv(spec); return; }
    if (spec.key === "dispatches") { fillDispatch(spec); return; }
    if (spec.key === "exportBills") { fillExport(spec); return; }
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

  function syncLookup(sel) {
    if (sel && window.Lookup) Lookup.sync(sel);
  }

  function ensureOption(sel, value, label) {
    if (!sel) return;
    var i;
    for (i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === value || sel.options[i].textContent.trim().toLowerCase() === label.toLowerCase()) {
        sel.selectedIndex = i;
        syncLookup(sel);
        return;
      }
    }
    var opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    sel.appendChild(opt);
    sel.value = value;
    syncLookup(sel);
  }

  function selectedLabel(id) {
    var sel = document.getElementById(id);
    if (!sel || !sel.value || !sel.selectedOptions.length) return "";
    return sel.selectedOptions[0].textContent.trim().replace(/\s+/g, " ");
  }

  function fieldVal(id) {
    var el = document.getElementById(id);
    return el ? String(el.value || "").trim() : "";
  }

  function flagOn(id) {
    var el = document.getElementById(id);
    return !!(el && el.checked);
  }

  function fillPurchase(spec) {
    ensureOption(document.getElementById("id_party"), "practice-supplier", spec.label);
    var acct = document.getElementById("id_purchase_account");
    if (acct && !acct.value) {
      var i;
      for (i = 0; i < acct.options.length; i++) {
        if (acct.options[i].value) {
          acct.selectedIndex = i;
          syncLookup(acct);
          break;
        }
      }
    }
    ensureOption(document.getElementById("eProduct"), "practice-rm", spec.productLabel);
    var qty = document.getElementById("eQty");
    var rate = document.getElementById("eRate");
    if (qty && !qty.value.trim()) qty.value = String(spec.qty);
    if (rate && !rate.value.trim()) rate.value = String(spec.rate);
    phase.setAttribute("data-filled-supplier", spec.label);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
    phase.setAttribute("data-filled-rate", String(spec.rate));
  }

  function fillBill(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    ensureOption(document.getElementById("eProduct"), "practice-fg", spec.productLabel);
    var qty = document.getElementById("eQty");
    var rate = document.getElementById("eRate");
    if (qty && !qty.value.trim()) qty.value = String(spec.qty);
    if (rate && !rate.value.trim()) rate.value = String(spec.rate);
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
    phase.setAttribute("data-filled-rate", String(spec.rate));
  }

  function fillExport(spec) {
    fillBill(spec);
    var sel = document.getElementById("id_supply_type");
    if (sel) {
      if (spec.supplyTypes.indexOf(sel.value) === -1) sel.value = spec.supply;
      phase.setAttribute("data-filled-supply", sel.value || spec.supply);
    } else {
      phase.setAttribute("data-filled-supply", spec.supply);
    }
  }

  function fillCredit(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    ensureOption(document.getElementById("id_against_bill"), "practice-tut-s-1", spec.against);
    var no = document.getElementById("id_against_bill_no");
    if (no && !no.value.trim()) no.value = spec.against;
    ensureOption(document.getElementById("eProduct"), "practice-fg", spec.productLabel);
    var qty = document.getElementById("eQty");
    var rate = document.getElementById("eRate");
    if (qty && !qty.value.trim()) qty.value = String(spec.qty);
    if (rate && !rate.value.trim()) rate.value = String(spec.rate);
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-against", spec.against);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
  }

  function fillPurchaseService(spec) {
    ensureOption(document.getElementById("id_party"), "practice-supplier", spec.label);
    var amt = document.getElementById("id_declared_amount");
    if (amt && (!String(amt.value || "").trim() || Number(amt.value) === 0)) {
      amt.value = String(spec.amount);
    }
    phase.setAttribute("data-filled-supplier", spec.label);
    phase.setAttribute("data-filled-amount", String(spec.amount));
  }

  function fillPurchaseDebit(spec) {
    ensureOption(document.getElementById("id_party"), "practice-supplier", spec.label);
    ensureOption(document.getElementById("id_against_purchase"), "practice-tut-p-1", spec.against);
    ensureOption(document.getElementById("eProduct"), "practice-rm", spec.productLabel);
    var qty = document.getElementById("eQty");
    var rate = document.getElementById("eRate");
    if (qty && !qty.value.trim()) qty.value = String(spec.qty);
    if (rate && !rate.value.trim()) rate.value = String(spec.rate);
    phase.setAttribute("data-filled-supplier", spec.label);
    phase.setAttribute("data-filled-against", spec.against);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
  }

  function fillPurchaseChallan(spec) {
    ensureOption(document.getElementById("id_party"), "practice-supplier", spec.label);
    ensureOption(document.getElementById("eProduct"), "practice-rm", spec.productLabel);
    var qty = document.getElementById("eQty");
    if (qty && !qty.value.trim()) qty.value = String(spec.qty);
    var printRate = document.getElementById("id_print_with_rate");
    if (printRate) printRate.checked = false;
    phase.setAttribute("data-filled-supplier", spec.label);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
  }

  function fillCreditNoInv(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    var amt = document.getElementById("id_declared_amount");
    if (amt && (!String(amt.value || "").trim() || Number(amt.value) === 0)) {
      amt.value = String(spec.amount);
    }
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-amount", String(spec.amount));
  }

  function lineNamed(suffix) {
    return document.querySelector("[name$='-" + suffix + "']");
  }

  function fillDispatch(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    var vehicle = document.getElementById("id_vehicle_number");
    var transport = document.getElementById("id_transport_name");
    if (vehicle && !vehicle.value.trim()) vehicle.value = spec.vehicle;
    if (transport && !transport.value.trim()) transport.value = spec.transport;
    var payload = lineNamed("packing_payload") || lineNamed("packing_qty");
    if (payload && (!payload.value || payload.value === "{}")) {
      payload.value = JSON.stringify({ "tutorial-reel": { qty: "1", weight: "0" } });
    }
    var product = document.getElementById("id_lines-0-product") || lineNamed("product");
    ensureOption(product, "practice-fg", spec.productLabel);
    if (product) product.dispatchEvent(new Event("change", { bubbles: true }));
    var row = document.querySelector(".dline-row");
    if (row) {
      row.classList.add("is-kg");
      row.classList.remove("not-kg");
    }
    var qty = lineNamed("units");
    var wt = lineNamed("weight_kg");
    if (qty && !String(qty.value || "").trim()) qty.value = String(spec.qty);
    if (wt && !String(wt.value || "").trim()) wt.value = String(spec.qty);
    var pack = document.querySelector(".dline-pack-sel");
    if (pack) {
      if (!pack.id) pack.id = "dispatchPack";
      ensureOption(pack, spec.packCode, spec.packLabel);
      var nos = pack.closest(".dline-pack-row") && pack.closest(".dline-pack-row").querySelector(".dline-pack-nos");
      if (nos && !String(nos.value || "").trim()) nos.value = "1";
    }
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
    phase.setAttribute("data-filled-packing", spec.packLabel);
    phase.setAttribute("data-filled-vehicle", spec.vehicle);
  }

  function fillService(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    var desc = document.getElementById("eDesc");
    var qty = document.getElementById("eQty");
    var rate = document.getElementById("eRate");
    var amt = document.getElementById("eAmt");
    if (desc && !desc.value.trim()) desc.value = spec.charge;
    if (qty && !qty.value.trim()) qty.value = "1";
    if (rate && !rate.value.trim()) rate.value = String(spec.amount);
    if (amt && !String(amt.value || "").trim()) amt.value = String(spec.amount);
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-amount", String(spec.amount));
  }

  function lineAmount() {
    var amt = Number(fieldVal("eAmt") || "");
    if (amt) return amt;
    var qty = Number(fieldVal("eQty") || "");
    var rate = Number(fieldVal("eRate") || "");
    if (qty && rate) return qty * rate;
    var declared = Number(fieldVal("id_declared_amount") || "");
    if (declared) return declared;
    return Number(phase.getAttribute("data-filled-amount") || "");
  }

  function passCoach(message) {
    text.textContent = message;
    passed = true;
    if (phase.getAttribute("data-next")) {
      nextBtn.hidden = false;
      nextBtn.textContent = "Next";
    } else {
      nextBtn.hidden = true;
    }
  }

  function savePurchase() {
    var spec = rule();
    var supplier = selectedLabel("id_party") || phase.getAttribute("data-filled-supplier") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    var rate = Number(fieldVal("eRate") || phase.getAttribute("data-filled-rate") || "");
    if (phase.getAttribute("data-details-open") !== "1") {
      text.textContent = "Open Purchase Details once (G.R, order, transport), then Save.";
      return;
    }
    if (flagOn("id_is_cash") || flagOn("id_has_orders") || flagOn("id_has_challans")) {
      text.textContent = "Leave Cash Purchase, Orders, and Challans off.";
      return;
    }
    if (!fieldVal("id_purchase_account")) {
      text.textContent = "Select the first PUR A/c already in the list.";
      return;
    }
    if (supplier.toLowerCase() !== spec.label.toLowerCase()
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty || rate !== spec.rate) {
      text.textContent = "Supplier must be Tutorial Supplier, product Tutorial RM, qty 25, rate 80.";
      return;
    }
    var store = readStore();
    store.purchases = [{
      no: spec.no, amount: spec.amount, supplier: spec.label,
      product: spec.productLabel, qty: spec.qty, rate: spec.rate
    }];
    writeStore(store);
    passCoach("Practice save — nothing stored. A real save would add stock and a supplier payable.");
  }

  function savePurchaseService() {
    var spec = rule();
    var supplier = selectedLabel("id_party") || phase.getAttribute("data-filled-supplier") || "";
    var product = selectedLabel("eProduct") || "";
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Purchase off.";
      return;
    }
    if (product) {
      text.textContent = "Leave product empty. Amount 500 only.";
      return;
    }
    if (supplier.toLowerCase() !== spec.label.toLowerCase()
        || Number(fieldVal("id_declared_amount") || phase.getAttribute("data-filled-amount") || "") !== spec.amount) {
      text.textContent = "Supplier must be Tutorial Supplier, amount 500.";
      return;
    }
    var store = readStore();
    store.servicePurchases = [{
      amount: spec.amount, supplier: spec.label
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function savePurchaseDebit() {
    var spec = rule();
    var supplier = selectedLabel("id_party") || phase.getAttribute("data-filled-supplier") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Purchase off.";
      return;
    }
    if (supplier.toLowerCase() !== spec.label.toLowerCase()
        || againstNo() !== spec.against
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty) {
      text.textContent = "Against TUT-P-1, product Tutorial RM, qty 5.";
      return;
    }
    var store = readStore();
    store.purchaseDebitNotes = [{
      against: spec.against, supplier: spec.label,
      product: spec.productLabel, qty: spec.qty, rate: spec.rate
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function savePurchaseDebitNoInv() {
    var spec = rule();
    var supplier = selectedLabel("id_party") || phase.getAttribute("data-filled-supplier") || "";
    var product = selectedLabel("eProduct") || "";
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Purchase off.";
      return;
    }
    if (product) {
      text.textContent = "Leave product empty. Amount 100 only.";
      return;
    }
    if (supplier.toLowerCase() !== spec.label.toLowerCase()
        || Number(fieldVal("id_declared_amount") || phase.getAttribute("data-filled-amount") || "") !== spec.amount) {
      text.textContent = "Supplier must be Tutorial Supplier, amount 100.";
      return;
    }
    var store = readStore();
    store.purchaseDebitNoInv = [{
      amount: spec.amount, supplier: spec.label
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function savePurchaseChallan() {
    var spec = rule();
    var supplier = selectedLabel("id_party") || phase.getAttribute("data-filled-supplier") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    if (flagOn("id_print_with_rate")) {
      text.textContent = "Leave Print Challan with Rate off.";
      return;
    }
    if (supplier.toLowerCase() !== spec.label.toLowerCase()
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty) {
      text.textContent = "Supplier must be Tutorial Supplier, product Tutorial RM, qty 10.";
      return;
    }
    var store = readStore();
    store.purchaseChallans = [{
      supplier: spec.label, product: spec.productLabel, qty: spec.qty
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function saveBill() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    var rate = Number(fieldVal("eRate") || phase.getAttribute("data-filled-rate") || "");
    if (phase.getAttribute("data-details-open") !== "1") {
      text.textContent = "Open Sale Details once (G.R, order, transport), then Save+Print.";
      return;
    }
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Sales off.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty || rate !== spec.rate) {
      text.textContent = "Customer must be Tutorial Customer, product Tutorial FG, qty 10, rate 100.";
      return;
    }
    var store = readStore();
    store.bills = [{
      no: spec.no, amount: spec.amount, customer: spec.label,
      product: spec.productLabel, qty: spec.qty, rate: spec.rate
    }];
    writeStore(store);
    passCoach("Practice save — nothing stored. A real save would remove stock and raise a customer debit.");
  }

  function saveService() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = selectedLabel("eProduct") || "";
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Sales off.";
      return;
    }
    if (product) {
      text.textContent = "Leave product empty. Amount 500 only.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase() || lineAmount() !== spec.amount) {
      text.textContent = "Customer must be Tutorial Customer, amount 500.";
      return;
    }
    var store = readStore();
    store.serviceBills = [{
      amount: spec.amount, customer: spec.label, charge: spec.charge
    }];
    writeStore(store);
    passCoach("Practice save — nothing stored. A service invoice does not move stock.");
  }

  function againstNo() {
    return (
      fieldVal("id_against_bill_no") || selectedLabel("id_against_bill") ||
      selectedLabel("id_against_purchase") ||
      phase.getAttribute("data-filled-against") || ""
    ).replace(/\s+/g, " ").toUpperCase();
  }

  function saveCredit() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Sales off.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || againstNo() !== spec.against
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty) {
      text.textContent = "Against TUT-S-1, product Tutorial FG, qty 2.";
      return;
    }
    var store = readStore();
    store.creditNotes = [{
      against: spec.against, customer: spec.label,
      product: spec.productLabel, qty: spec.qty, rate: spec.rate
    }];
    writeStore(store);
    passCoach("Practice save — nothing stored. A real credit note puts stock back and reduces that invoice.");
  }

  function saveCreditNoInv() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = selectedLabel("eProduct") || "";
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Sales off.";
      return;
    }
    if (product) {
      text.textContent = "Leave product empty. Amount 100 only.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || Number(fieldVal("id_declared_amount") || phase.getAttribute("data-filled-amount") || "") !== spec.amount) {
      text.textContent = "Customer must be Tutorial Customer, amount 100.";
      return;
    }
    var store = readStore();
    store[spec.key] = [{
      amount: spec.amount, customer: spec.label
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function lineLabel(suffix) {
    var sel = document.getElementById("id_lines-0-" + suffix) || lineNamed(suffix);
    if (!sel || !sel.value || !sel.selectedOptions || !sel.selectedOptions.length) return "";
    return sel.selectedOptions[0].textContent.trim().replace(/\s+/g, " ");
  }

  function packingName() {
    var pack = document.querySelector(".dline-pack-sel");
    if (pack && pack.value && pack.selectedOptions.length) {
      return pack.selectedOptions[0].textContent.trim().replace(/\s+/g, " ");
    }
    return phase.getAttribute("data-filled-packing") || "";
  }

  function dispatchQty() {
    var wt = Number(fieldVal("id_lines-0-weight_kg") || (lineNamed("weight_kg") && lineNamed("weight_kg").value) || "");
    var qty = Number(fieldVal("id_lines-0-units") || (lineNamed("units") && lineNamed("units").value) || "");
    return wt || qty || Number(phase.getAttribute("data-filled-qty") || "");
  }

  function showDispatchDetail() {
    var box = document.getElementById("tutorialDispatchDetail");
    if (box) box.hidden = false;
  }

  function saveDispatch() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = (lineLabel("product") || phase.getAttribute("data-filled-product") || "").toLowerCase();
    var qty = dispatchQty();
    var packing = packingName().toLowerCase();
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || product !== spec.product
        || qty !== spec.qty
        || packing !== spec.packLabel.toLowerCase()) {
      text.textContent = "Customer Tutorial Customer, product Tutorial FG, qty 10, packing Tutorial reel.";
      return;
    }
    var store = readStore();
    store.dispatches = [{
      customer: spec.label, product: spec.productLabel, qty: spec.qty,
      packing: spec.packLabel, vehicle: fieldVal("id_vehicle_number") || spec.vehicle
    }];
    writeStore(store);
    showDispatchDetail();
    passCoach("Practice save — nothing stored. The slip is not a tax invoice. Stock leaves when the gate scans the slip, which this course does not do.");
  }

  function exportSupply() {
    return (fieldVal("id_supply_type") || phase.getAttribute("data-filled-supply") || "").toUpperCase();
  }

  function saveExport() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var product = selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "";
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    var rate = Number(fieldVal("eRate") || phase.getAttribute("data-filled-rate") || "");
    var supply = exportSupply();
    if (flagOn("id_is_cash")) {
      text.textContent = "Leave Cash Sales off.";
      return;
    }
    if (spec.supplyTypes.indexOf(supply) === -1) {
      text.textContent = "Set Supply to EXPWP, EXPWOP, or DEXP.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || product.toLowerCase() !== spec.product
        || qty !== spec.qty || rate !== spec.rate) {
      text.textContent = "Customer must be Tutorial Customer, product Tutorial FG, qty 1, rate 100.";
      return;
    }
    var store = readStore();
    store.exportBills = [{
      amount: spec.amount, customer: spec.label,
      product: spec.productLabel, qty: spec.qty, rate: spec.rate, supply: supply
    }];
    writeStore(store);
    passCoach("Practice save — nothing stored. Export supply type is what changes. Stock behaviour matches a sales invoice on a real save.");
  }

  function practiceSave() {
    if (rule().key === "purchases") { savePurchase(); return; }
    if (rule().key === "servicePurchases") { savePurchaseService(); return; }
    if (rule().key === "purchaseDebitNotes") { savePurchaseDebit(); return; }
    if (rule().key === "purchaseDebitNoInv") { savePurchaseDebitNoInv(); return; }
    if (rule().key === "purchaseChallans") { savePurchaseChallan(); return; }
    if (rule().key === "bills") { saveBill(); return; }
    if (rule().key === "serviceBills") { saveService(); return; }
    if (rule().key === "creditNotes") { saveCredit(); return; }
    if (rule().key === "creditNoInv" || rule().key === "debitNotes") { saveCreditNoInv(); return; }
    if (rule().key === "dispatches") { saveDispatch(); return; }
    if (rule().key === "exportBills") { saveExport(); return; }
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
    passCoach("Practice save — nothing stored.");
  }

  function practiceDelete() {
    var spec = rule();
    var store = readStore();
    store[spec.key] = [];
    writeStore(store);
    text.textContent = "Practice " + phase.getAttribute("data-role") + " dropped. Nothing stored.";
  }

  function showPreview() {
    if (phase.getAttribute("data-role") === "purchase") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — TUT-P-1 · Tutorial Supplier · Tutorial RM 25 × 80 = 2,000. Nothing stored.";
      return;
    }
    if (phase.getAttribute("data-role") === "purchase_service") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — Tutorial Supplier · amount 500. Nothing stored. No stock, no inventory line.";
      return;
    }
    if (phase.getAttribute("data-role") === "purchase_debit") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — against TUT-P-1 · Tutorial RM qty 5. Nothing stored. Stock would leave. Purchase would reduce.";
      return;
    }
    if (phase.getAttribute("data-role") === "purchase_debit_no_inv") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — Tutorial Supplier · amount 100. Nothing stored. Money only.";
      return;
    }
    if (phase.getAttribute("data-role") === "purchase_challan") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — Tutorial Supplier · Tutorial RM qty 10. Nothing stored. Paper only. No payable. No stock.";
      return;
    }
    if (phase.getAttribute("data-role") === "bill") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — TUT-S-1 · Tutorial Customer · Tutorial FG 10 × 100 = 1,000. Nothing stored.";
      return;
    }
    if (phase.getAttribute("data-role") === "service") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — Tutorial Customer · amount 500. Nothing stored. No stock.";
      return;
    }
    if (phase.getAttribute("data-role") === "credit") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — against TUT-S-1 · Tutorial FG qty 2. Nothing stored. Stock would return.";
      return;
    }
    if (phase.getAttribute("data-role") === "credit_no_inv") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — Tutorial Customer · amount 100. Nothing stored. Money only. Stock stays.";
      return;
    }
    if (phase.getAttribute("data-role") === "debit") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — Tutorial Customer · amount 100. Nothing stored. Extra customer debit. No stock.";
      return;
    }
    if (phase.getAttribute("data-role") === "dispatch") {
      previewBox(document.getElementById("dispatchForm")).textContent =
        "Practice print — Tutorial Customer · Tutorial FG qty 10 · Tutorial reel. Nothing stored. Not a tax invoice.";
      return;
    }
    if (phase.getAttribute("data-role") === "export") {
      previewBox(document.getElementById("salesForm")).textContent =
        "Practice print — Tutorial Customer · Tutorial FG 1 × 100. Export supply. Nothing stored. Stock would leave like a sales invoice.";
      return;
    }
    var nameEl = document.getElementById("id_name");
    var stateEl = document.getElementById("id_state_code");
    previewBox(document.getElementById("partyForm") || document.getElementById("productForm")).textContent =
      "Practice print — " + ((nameEl && nameEl.value) || rule().label)
      + (stateEl && stateEl.value ? ", state " + stateEl.value : "")
      + ". Nothing stored.";
  }

  function previewBox(anchor) {
    var box = document.getElementById("tutorialPreview");
    if (!box) {
      box = document.createElement("div");
      box.id = "tutorialPreview";
      (anchor || document.body).insertAdjacentElement(anchor ? "afterend" : "beforeend", box);
    }
    return box;
  }

  function paintList() {
    var role = phase.getAttribute("data-role");
    if (role === "product") paintProducts();
    else if (role === "packing") paintPacking();
    else if (role === "purchase") paintPurchases();
    else if (role === "purchase_service") paintServicePurchases();
    else if (role === "purchase_debit") paintPurchaseDebits();
    else if (role === "purchase_debit_no_inv") paintPurchaseDebitNoInv();
    else if (role === "purchase_challan") paintPurchaseChallans();
    else if (role === "bank") paintBanks();
    else if (role === "bill") paintBills();
    else if (role === "service") paintServiceBills();
    else if (role === "credit") paintCreditNotes();
    else if (role === "credit_no_inv") paintCreditNoInv();
    else if (role === "dispatch") paintDispatches();
    else if (role === "export") paintExportBills();
    else if (role === "debit") paintDebitNotes();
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

  function paintBanks() {
    var grid = document.getElementById("bankGrid");
    if (!grid) return;
    var store = readStore();
    (store.banks || []).forEach(function (c) {
      if (!c || !c.name) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, c.name);
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "—");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPurchases() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.purchases || []).forEach(function (c) {
      if (!c || !c.no) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Purchase Invoice");
      addCell(tr, c.no);
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, "—");
      addCell(tr, "2,000.00");
      addCell(tr, "0.00");
      addCell(tr, "2,000.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintServicePurchases() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.servicePurchases || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Service Charges Purchase");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, "—");
      addCell(tr, "500.00");
      addCell(tr, "0.00");
      addCell(tr, "500.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPurchaseDebits() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.purchaseDebitNotes || []).forEach(function (c) {
      if (!c || !c.against) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Debit Note");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, c.against);
      addCell(tr, (c.product || "Tutorial RM") + " × " + (c.qty || 5));
      addCell(tr, "400.00");
      addCell(tr, "0.00");
      addCell(tr, "400.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPurchaseDebitNoInv() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.purchaseDebitNoInv || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Debit Note Without Inventory");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, "—");
      addCell(tr, "100.00");
      addCell(tr, "0.00");
      addCell(tr, "100.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPurchaseChallans() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.purchaseChallans || []).forEach(function (c) {
      if (!c || !c.qty) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Purchase Challan");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, "—");
      addCell(tr, (c.product || "Tutorial RM") + " × " + (c.qty || 10));
      addCell(tr, "0.00");
      addCell(tr, "0.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintBills() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.bills || []).forEach(function (c) {
      if (!c || !c.no) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, c.no);
      addCell(tr, "Sales Invoice");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "1,000.00");
      addCell(tr, "0.00");
      addCell(tr, "1,000.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintServiceBills() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.serviceBills || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Service Charges Invoice");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "500.00");
      addCell(tr, "0.00");
      addCell(tr, "500.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintCreditNotes() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.creditNotes || []).forEach(function (c) {
      if (!c || !c.against) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Credit Note");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "200.00");
      addCell(tr, "0.00");
      addCell(tr, "200.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintCreditNoInv() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.creditNoInv || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Credit Note Without Inventory");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "100.00");
      addCell(tr, "0.00");
      addCell(tr, "100.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintDebitNotes() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.debitNotes || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Sales Debit Note");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "100.00");
      addCell(tr, "0.00");
      addCell(tr, "100.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintExportBills() {
    var grid = document.getElementById("bGrid");
    if (!grid) return;
    var store = readStore();
    (store.exportBills || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Export Invoice");
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "—");
      addCell(tr, "100.00");
      addCell(tr, "0.00");
      addCell(tr, "100.00");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintDispatches() {
    var grid = document.getElementById("dispatchReport");
    if (!grid) return;
    var store = readStore();
    (store.dispatches || []).forEach(function (c) {
      if (!c || !c.customer) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer);
      addCell(tr, "—");
      addCell(tr, c.vehicle || "—");
      addCell(tr, "Unbilled");
      addCell(tr, "Practice");
      addCell(tr, "No");
      addCell(tr, "—");
      addCell(tr, "");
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
    var form = document.getElementById("partyForm") || document.getElementById("productForm") || document.getElementById("packForm") || document.getElementById("purchaseForm") || document.getElementById("bankForm") || document.getElementById("salesForm") || document.getElementById("dispatchForm");
    if (form) {
      form.removeAttribute("action");
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        practiceSave();
      }, true);
    }
    var del = document.getElementById("partyDeleteForm") || document.getElementById("productDeleteForm") || document.getElementById("packDeleteForm") || document.getElementById("purchaseDeleteForm") || document.getElementById("bankDeleteForm") || document.getElementById("billDeleteForm");
    if (del) del.removeAttribute("action");
    ensurePrices();
    document.addEventListener("click", function (ev) {
      var print = ev.target.closest(".ibar.print");
      if (print) {
        ev.preventDefault();
        ev.stopPropagation();
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
        return;
      }
      if (ev.target.closest("#dispatchMakeBill")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Do not press Make Bill. The slip is not a tax invoice.";
        return;
      }
      if (document.getElementById("dispatchForm") && ev.target.closest('a[href*="/print/"]')) {
        ev.preventDefault();
        ev.stopPropagation();
        showPreview();
        return;
      }
      if (ev.target.closest("#productPrices")) {
        ev.preventDefault();
        ev.stopPropagation();
        showPriceNote();
        phase.setAttribute("data-prices-open", "1");
        if (steps[index] && steps[index].need === "prices") nextBtn.hidden = false;
        return;
      }
      if (ev.target.closest("#btnDetails")) {
        phase.setAttribute("data-details-open", "1");
        if (steps[index] && steps[index].need === "details") nextBtn.hidden = false;
        return;
      }
      if (ev.target.closest("#btnProfile")) {
        ev.preventDefault();
        ev.stopPropagation();
        var role = phase.getAttribute("data-role");
        text.textContent = (role === "purchase" || role === "purchase_service" || role === "purchase_debit" || role === "purchase_debit_no_inv" || role === "purchase_challan")
          ? "Practice supplier Tutorial Supplier. Nothing stored."
          : "Practice customer Tutorial Customer. Nothing stored.";
        return;
      }
      if (ev.target.closest("#purAcAdd")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Pick a PUR A/c already in the list. Nothing stored.";
        return;
      }
      if (ev.target.closest("#btnPartyDelete") || ev.target.closest("#btnProductDelete")
          || ev.target.closest("#btnPackDelete") || ev.target.closest("#btnBankDelete")
          || ev.target.closest(".ibar.del")) {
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
      if (ev.key === "F6") {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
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

  function armTutorialNew() {
    var dest = phase.getAttribute("data-new");
    if (!dest) return;
    document.addEventListener("click", function (ev) {
      var link = ev.target.closest("#billNew, #dispatchNew, a.ibar.new");
      if (!link) return;
      ev.preventDefault();
      location.href = dest;
    }, true);
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "F2") return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
      location.href = dest;
    }, true);
  }

  paintList();
  armTutorialNew();
  if (page === "form") armForm();
  if (page === "list" && phase.getAttribute("data-role") === "packing") armPackingList();

  fetch(phase.getAttribute("data-steps"))
    .then(function (r) { return r.json(); })
    .then(function (data) {
      steps = (data.pages && data.pages[page]) || [];
      if (!steps.length) return;
      show(steps[0]);
      nextBtn.addEventListener("click", function () {
        if (passed && phase.getAttribute("data-next") && index >= steps.length - 1) {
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
