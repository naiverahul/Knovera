(function () {
  var DONE = "knoveraTutorialDone";
  var COOKIE = "knovera_tutorial";

  function cookiePath() {
    var p = (window.__SCRIPT_PREFIX__ || "").replace(/\/$/, "");
    return p ? p + "/" : "/";
  }

  function setOn() {
    document.cookie = COOKIE + "=1; Path=" + cookiePath() + "; SameSite=Lax";
  }

  function clearPractice() {
    var path = cookiePath();
    document.cookie = COOKIE + "=; Path=" + path + "; Max-Age=0; SameSite=Lax";
    if (path !== "/") {
      document.cookie = COOKIE + "=; Path=/; Max-Age=0; SameSite=Lax";
    }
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
    },
    purchase_journal_credit: {
      key: "purchaseJournalCredits", label: "Tutorial Supplier", amount: 100,
      saveMsg: "Practice save — nothing stored. Supplier credit. No stock."
    },
    receipt: {
      key: "receipts", label: "Tutorial Customer", amount: 1000,
      note: "Tutorial receipt", against: "TUT-S-1", bank: "Tutorial Bank",
      accountValue: "practice-customer",
      saveMsg: "Practice save — nothing stored. Cash posts to cash. Bank posts to the bank account. Adjust settles a bill. Adjust 0 would be on account. None of that is written."
    },
    payment: {
      key: "payments", label: "Tutorial Supplier", amount: 2000,
      note: "Tutorial payment", against: "TUT-P-1",
      accountValue: "practice-supplier",
      saveMsg: "Practice save — nothing stored. This is money out to the supplier."
    },
    production: {
      key: "productions", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 10,
      saveMsg: "Practice save — nothing stored. A real entry adds finished goods to stock."
    },
    empty_return: {
      key: "emptyReturns", label: "Tutorial Customer",
      pack: "tutorial reel", packLabel: "Tutorial reel", packCode: "tutorial-reel",
      qty: 1,
      saveMsg: "Practice save — nothing stored. Dispatch sent the reel out. This screen is how it comes back. The practice dispatch was not stored, so the real \"with customer\" report will not change."
    },
    booking: {
      key: "bookings", label: "Tutorial Customer", product: "tutorial fg",
      productLabel: "Tutorial FG", qty: 10, rate: 100, amount: 1000, no: "TUT-BK-1",
      saveMsg: "Practice save — nothing stored. A real booking reserves quantity. Confirm and Dispatch would move it toward a slip. Those actions are blocked while the cookie is set."
    },
    other_expense: {
      key: "otherExpenses", amount: 100, note: "Tutorial expense",
      saveMsg: "Practice save — nothing stored. Pay and Cancel move money on a real save. The lock rejects them anyway."
    }
  };

  function rule() {
    var step = steps[index];
    var id = (step && step.check) || phase.getAttribute("data-role");
    return RULES[id] || RULES.customer;
  }

  function show(step) {
    if (step && step.target === "#dispatchMakeBill") showDispatchDetail();
    if (step && (step.target === "#bookingConfirm" || step.target === "#bookingDispatch")) showBookingDetail();
    if (step && (step.target === "#expensePay" || step.target === "#expenseCancel")) showExpenseActions();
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
    if (spec.key === "servicePurchases" || spec.key === "purchaseDebitNoInv" || spec.key === "purchaseJournalCredits") { fillPurchaseService(spec); return; }
    if (spec.key === "purchaseDebitNotes") { fillPurchaseDebit(spec); return; }
    if (spec.key === "purchaseChallans") { fillPurchaseChallan(spec); return; }
    if (spec.key === "bills") { fillBill(spec); return; }
    if (spec.key === "serviceBills") { fillService(spec); return; }
    if (spec.key === "creditNotes") { fillCredit(spec); return; }
    if (spec.key === "creditNoInv" || spec.key === "debitNotes") { fillCreditNoInv(spec); return; }
    if (spec.key === "dispatches") { fillDispatch(spec); return; }
    if (spec.key === "exportBills") { fillExport(spec); return; }
    if (spec.key === "receipts" || spec.key === "payments") { fillReceipt(spec); return; }
    if (spec.key === "productions") { fillProduction(spec); return; }
    if (spec.key === "emptyReturns") { fillEmptyReturn(spec); return; }
    if (spec.key === "bookings") { fillBooking(spec); return; }
    if (spec.key === "otherExpenses") { fillExpense(spec); return; }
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

  function fillProduction(spec) {
    var sel = document.getElementById("eProduct");
    ensureOption(sel, "practice-fg", spec.productLabel);
    if (sel) sel.dispatchEvent(new Event("change", {bubbles: true}));
    var qty = document.getElementById("eQty");
    if (qty && !String(qty.value || "").trim()) qty.value = String(spec.qty);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
  }

  function fillEmptyReturn(spec) {
    ensureOption(document.getElementById("id_party"), "practice-customer", spec.label);
    ensureOption(document.getElementById("id_lines-0-packaging_type"), spec.packCode, spec.packLabel);
    var qty = document.getElementById("id_lines-0-qty");
    if (qty && !String(qty.value || "").trim()) qty.value = String(spec.qty);
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-packing", spec.packLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
  }

  function fillBooking(spec) {
    var sale = document.querySelector('input[name=kindPick][value=sale]');
    if (sale) sale.checked = true;
    ensureOption(document.getElementById("party"), "practice-customer", spec.label);
    var prod = document.querySelector("#lineBody .p-prod");
    var qty = document.querySelector("#lineBody .p-qty");
    var rate = document.querySelector("#lineBody .p-rate");
    if (!prod) {
      var add = document.getElementById("btnAdd");
      if (add) add.click();
      prod = document.querySelector("#lineBody .p-prod");
      qty = document.querySelector("#lineBody .p-qty");
      rate = document.querySelector("#lineBody .p-rate");
    }
    ensureOption(prod, "practice-fg", spec.productLabel);
    if (prod) prod.dispatchEvent(new Event("change", {bubbles: true}));
    if (qty && !String(qty.value || "").trim()) qty.value = String(spec.qty);
    if (rate && !String(rate.value || "").trim()) rate.value = String(spec.rate);
    if (qty) qty.dispatchEvent(new Event("input", {bubbles: true}));
    if (rate) rate.dispatchEvent(new Event("input", {bubbles: true}));
    var proc = document.getElementById("addProcessing");
    if (proc) {
      proc.checked = false;
      proc.dispatchEvent(new Event("change", {bubbles: true}));
    }
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-product", spec.productLabel);
    phase.setAttribute("data-filled-qty", String(spec.qty));
    phase.setAttribute("data-filled-rate", String(spec.rate));
  }

  function fillExpense(spec) {
    var amt = document.getElementById("id_amount");
    var note = document.getElementById("id_detail");
    if (amt && !String(amt.value || "").trim()) amt.value = String(spec.amount);
    if (note && !String(note.value || "").trim()) note.value = spec.note;
    phase.setAttribute("data-filled-amount", String(spec.amount));
    phase.setAttribute("data-filled-note", spec.note);
  }

  function fillReceipt(spec) {
    var cash = document.querySelector("input[name=deposit][value=cash]");
    if (cash) {
      cash.checked = true;
      cash.dispatchEvent(new Event("change", {bubbles: true}));
    }
    var accountValue = spec.accountValue || "practice-customer";
    ensureOption(document.getElementById("accountPick"), accountValue, spec.label);
    var key = document.getElementById("accountKey");
    if (key) key.value = accountValue;
    var amt = document.getElementById("entryAmount");
    if (amt && !String(amt.value || "").trim()) amt.value = String(spec.amount);
    var note = document.getElementById("id_note");
    if (note && spec.note && !note.value.trim()) note.value = spec.note;
    keepPracticeBill();
    phase.setAttribute("data-filled-customer", spec.label);
    phase.setAttribute("data-filled-amount", String(spec.amount));
    if (spec.note) phase.setAttribute("data-filled-note", spec.note);
    phase.setAttribute("data-filled-against", spec.against);
  }

  function paintPracticeBill(spec) {
    var body = document.querySelector("#billGrid tbody");
    if (!body) return;
    var empty = document.getElementById("billEmpty");
    if (empty) empty.style.display = "none";
    var row = body.querySelector("tr[data-practice]");
    if (!row) {
      row = document.createElement("tr");
      row.dataset.practice = "1";
      row.innerHTML = "<td></td><td>" + spec.against + "</td><td>Practice</td>"
        + "<td class=\"num\">" + spec.amount.toFixed(2) + "</td>"
        + "<td class=\"num\">" + spec.amount.toFixed(2) + "</td>"
        + "<td class=\"num\"><input type=\"number\" class=\"adj-inp\" value=\"" + spec.amount + "\"></td>"
        + "<td></td>";
      body.insertBefore(row, body.firstChild);
    }
    var inp = row.querySelector(".adj-inp");
    if (inp && (!inp.value || Number(inp.value) === 0)) inp.value = String(spec.amount);
  }

  var practiceBillWatch = false;
  function keepPracticeBill() {
    var spec = rule();
    if (!spec || !spec.against) return;
    var body = document.querySelector("#billGrid tbody");
    if (!body) return;
    paintPracticeBill(spec);
    if (practiceBillWatch) return;
    practiceBillWatch = true;
    new MutationObserver(function () {
      var live = rule();
      if (!live || !live.against) return;
      if (!body.querySelector("tr[data-practice]")) paintPracticeBill(live);
    }).observe(body, {childList: true});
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

  function savePurchaseJournalCredit() {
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
    store.purchaseJournalCredits = [{
      amount: spec.amount, supplier: spec.label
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

  function receiptDeposit() {
    var el = document.querySelector("input[name=deposit]:checked");
    return el ? el.value : "";
  }

  function receiptAmount() {
    var n = Number(fieldVal("entryAmount") || "");
    if (n) return n;
    var total = document.getElementById("totalAmount");
    if (total && Number(total.value)) return Number(total.value);
    return Number(phase.getAttribute("data-filled-amount") || "");
  }

  function receiptAdjusted(spec) {
    var rows = document.querySelectorAll("#billGrid tbody tr");
    var i;
    for (i = 0; i < rows.length; i++) {
      var no = (rows[i].cells[1] && rows[i].cells[1].textContent || "").trim();
      var inp = rows[i].querySelector(".adj-inp");
      if (no === spec.against && inp && Number(inp.value) === spec.amount) return true;
    }
    return false;
  }

  function saveReceipt() {
    var spec = rule();
    var customer = selectedLabel("accountPick") || phase.getAttribute("data-filled-customer") || "";
    var note = (fieldVal("id_note") || phase.getAttribute("data-filled-note") || "").replace(/\s+/g, " ");
    if (phase.getAttribute("data-bank-open") !== "1") {
      text.textContent = "Switch Deposit to Bank once, name Tutorial Bank, cheque no, UPI, NEFT. Switch back to Cash.";
      return;
    }
    if (receiptDeposit() !== "cash") {
      text.textContent = "Switch Deposit back to Cash. The required save stays cash.";
      return;
    }
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || receiptAmount() !== spec.amount
        || note.toLowerCase() !== spec.note.toLowerCase()
        || !receiptAdjusted(spec)) {
      text.textContent = "Account Tutorial Customer, amount 1,000, narration Tutorial receipt, adjust 1,000 on TUT-S-1.";
      return;
    }
    var store = readStore();
    store.receipts = [{
      amount: spec.amount, customer: spec.label, note: spec.note, against: spec.against
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function savePayment() {
    var spec = rule();
    var account = selectedLabel("accountPick") || phase.getAttribute("data-filled-customer") || "";
    if (receiptDeposit() !== "cash") {
      text.textContent = "Switch Deposit to Cash. The required save stays cash.";
      return;
    }
    if (account.toLowerCase() !== spec.label.toLowerCase()
        || receiptAmount() !== spec.amount
        || !receiptAdjusted(spec)) {
      text.textContent = "Account Tutorial Supplier, amount 2,000, adjust 2,000 on TUT-P-1.";
      return;
    }
    var store = readStore();
    store.payments = [{
      amount: spec.amount, supplier: spec.label, against: spec.against
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function saveProduction() {
    var spec = rule();
    var product = (selectedLabel("eProduct") || phase.getAttribute("data-filled-product") || "").toLowerCase();
    var qty = Number(fieldVal("eQty") || phase.getAttribute("data-filled-qty") || "");
    if (product.indexOf(spec.product) === -1 || qty !== spec.qty) {
      text.textContent = "Product Tutorial FG, qty 10.";
      return;
    }
    var store = readStore();
    store.productions = [{
      product: spec.productLabel, qty: spec.qty
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function saveEmptyReturn() {
    var spec = rule();
    var customer = selectedLabel("id_party") || phase.getAttribute("data-filled-customer") || "";
    var packing = (selectedLabel("id_lines-0-packaging_type") || phase.getAttribute("data-filled-packing") || "").toLowerCase();
    var qty = Number(fieldVal("id_lines-0-qty") || phase.getAttribute("data-filled-qty") || "");
    if (customer.toLowerCase() !== spec.label.toLowerCase()
        || packing.indexOf(spec.pack) === -1
        || qty !== spec.qty) {
      text.textContent = "Customer Tutorial Customer, type Tutorial reel, qty 1.";
      return;
    }
    var store = readStore();
    store.emptyReturns = [{
      customer: spec.label, packing: spec.packLabel, qty: spec.qty
    }];
    writeStore(store);
    passCoach(spec.saveMsg);
  }

  function showBookingDetail() {
    var box = document.getElementById("tutorialBookingDetail");
    if (box) box.hidden = false;
  }

  function saveBooking() {
    var spec = rule();
    var kindEl = document.querySelector("input[name=kindPick]:checked");
    var kind = kindEl ? kindEl.value : "sale";
    var customer = selectedLabel("party") || phase.getAttribute("data-filled-customer") || "";
    var prod = document.querySelector("#lineBody .p-prod");
    var product = "";
    if (prod && prod.selectedOptions && prod.selectedOptions.length) {
      product = prod.selectedOptions[0].textContent.trim().replace(/\s+/g, " ");
    }
    if (!product) product = phase.getAttribute("data-filled-product") || "";
    var qtyEl = document.querySelector("#lineBody .p-qty");
    var rateEl = document.querySelector("#lineBody .p-rate");
    var qty = Number((qtyEl && qtyEl.value) || phase.getAttribute("data-filled-qty") || "");
    var rate = Number((rateEl && rateEl.value) || phase.getAttribute("data-filled-rate") || "");
    if (kind === "purchase") {
      text.textContent = "Kind stays Customer.";
      return;
    }
    if (flagOn("addProcessing")) {
      text.textContent = "Leave Add processing cost off.";
      return;
    }
    if (customer.toLowerCase().indexOf(spec.label.toLowerCase()) === -1
        || product.toLowerCase().indexOf(spec.product) === -1
        || qty !== spec.qty || rate !== spec.rate) {
      text.textContent = "Kind Customer, party Tutorial Customer, product Tutorial FG, qty 10, rate 100. Leave Add processing cost off.";
      return;
    }
    var store = readStore();
    store.bookings = [{
      no: spec.no, customer: spec.label, product: spec.productLabel,
      qty: spec.qty, rate: spec.rate, amount: spec.amount
    }];
    writeStore(store);
    showBookingDetail();
    passCoach(spec.saveMsg);
  }

  function showExpenseActions() {
    var box = document.getElementById("tutorialExpenseActions");
    if (box) box.hidden = false;
  }

  function saveExpense() {
    var spec = rule();
    var amount = Number(fieldVal("id_amount") || phase.getAttribute("data-filled-amount") || "");
    var note = (fieldVal("id_detail") || phase.getAttribute("data-filled-note") || "").replace(/\s+/g, " ").trim();
    if (amount !== spec.amount || note.toLowerCase() !== spec.note.toLowerCase()) {
      text.textContent = "Amount 100, narration Tutorial expense.";
      return;
    }
    var store = readStore();
    store.otherExpenses = [{
      amount: spec.amount, note: spec.note
    }];
    writeStore(store);
    showExpenseActions();
    passCoach(spec.saveMsg);
  }

  function practiceSave() {
    if (rule().key === "purchases") { savePurchase(); return; }
    if (rule().key === "servicePurchases") { savePurchaseService(); return; }
    if (rule().key === "purchaseDebitNotes") { savePurchaseDebit(); return; }
    if (rule().key === "purchaseDebitNoInv") { savePurchaseDebitNoInv(); return; }
    if (rule().key === "purchaseChallans") { savePurchaseChallan(); return; }
    if (rule().key === "purchaseJournalCredits") { savePurchaseJournalCredit(); return; }
    if (rule().key === "bills") { saveBill(); return; }
    if (rule().key === "serviceBills") { saveService(); return; }
    if (rule().key === "creditNotes") { saveCredit(); return; }
    if (rule().key === "creditNoInv" || rule().key === "debitNotes") { saveCreditNoInv(); return; }
    if (rule().key === "dispatches") { saveDispatch(); return; }
    if (rule().key === "exportBills") { saveExport(); return; }
    if (rule().key === "receipts") { saveReceipt(); return; }
    if (rule().key === "payments") { savePayment(); return; }
    if (rule().key === "productions") { saveProduction(); return; }
    if (rule().key === "emptyReturns") { saveEmptyReturn(); return; }
    if (rule().key === "bookings") { saveBooking(); return; }
    if (rule().key === "otherExpenses") { saveExpense(); return; }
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
    if (phase.getAttribute("data-role") === "purchase_journal_credit") {
      previewBox(document.getElementById("purchaseForm")).textContent =
        "Practice print — Tutorial Supplier · amount 100. Nothing stored. Supplier credit. No stock.";
      return;
    }
    if (phase.getAttribute("data-role") === "receipt") {
      var slip = phase.getAttribute("data-print-kind") === "slip";
      previewBox(document.getElementById("voucherEntryForm")).textContent = slip
        ? "Practice slip — Tutorial Customer · Cash · 1,000 against TUT-S-1. Nothing stored."
        : "Practice voucher — Tutorial Customer · Cash · 1,000 against TUT-S-1. Nothing stored.";
      return;
    }
    if (phase.getAttribute("data-role") === "payment") {
      var paySlip = phase.getAttribute("data-print-kind") === "slip";
      previewBox(document.getElementById("voucherEntryForm")).textContent = paySlip
        ? "Practice slip — Tutorial Supplier · Cash · 2,000 against TUT-P-1. Nothing stored."
        : "Practice voucher — Tutorial Supplier · Cash · 2,000 against TUT-P-1. Nothing stored.";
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
    if (phase.getAttribute("data-role") === "production") {
      previewBox(document.getElementById("entryForm")).textContent =
        "Practice print — Tutorial FG qty 10. Nothing stored. A real entry adds finished goods to stock.";
      return;
    }
    if (phase.getAttribute("data-role") === "empty_return") {
      previewBox(document.getElementById("emptyReturnForm")).textContent =
        "Practice print — Tutorial Customer · Tutorial reel qty 1. Nothing stored. Dispatch sent the reel out. This screen is how it comes back. The real \"with customer\" report will not change.";
      return;
    }
    if (phase.getAttribute("data-role") === "booking") {
      previewBox(document.getElementById("bookingForm")).textContent =
        "Practice print — TUT-BK-1 · Tutorial Customer · Tutorial FG 10 × 100. Nothing stored. A real booking reserves quantity.";
      return;
    }
    if (phase.getAttribute("data-role") === "other_expense") {
      previewBox(document.getElementById("otherExpenseForm")).textContent =
        "Practice print — Tutorial expense · amount 100. Nothing stored. Pay and Cancel move money on a real save.";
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
    else if (role === "purchase_journal_credit") paintPurchaseJournalCredits();
    else if (role === "receipt") paintReceipts();
    else if (role === "payment") paintPayments();
    else if (role === "bank") paintBanks();
    else if (role === "bill") paintBills();
    else if (role === "service") paintServiceBills();
    else if (role === "credit") paintCreditNotes();
    else if (role === "credit_no_inv") paintCreditNoInv();
    else if (role === "dispatch") paintDispatches();
    else if (role === "production") paintProductions();
    else if (role === "empty_return") paintEmptyReturns();
    else if (role === "booking") paintBookings();
    else if (role === "other_expense") paintOtherExpenses();
    else if (role === "customer_ledger") paintCustomerLedger();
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

  function paintPurchaseJournalCredits() {
    var grid = document.getElementById("pGrid");
    if (!grid) return;
    var store = readStore();
    (store.purchaseJournalCredits || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Journal Credit Note");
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

  function paintReceipts() {
    var grid = document.getElementById("vGrid");
    if (!grid) return;
    var store = readStore();
    (store.receipts || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer || "Tutorial Customer");
      addCell(tr, "1000.00");
      addCell(tr, "Cash");
      addCell(tr, "—");
      addCell(tr, c.against || "TUT-S-1");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintPayments() {
    var grid = document.getElementById("vGrid");
    if (!grid) return;
    var store = readStore();
    (store.payments || []).forEach(function (c) {
      if (!c || !c.amount) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.supplier || "Tutorial Supplier");
      addCell(tr, "2000.00");
      addCell(tr, "Cash");
      addCell(tr, "—");
      addCell(tr, c.against || "TUT-P-1");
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

  function paintProductions() {
    var grid = document.getElementById("enGrid");
    if (!grid) return;
    var store = readStore();
    (store.productions || []).forEach(function (c) {
      if (!c || !c.product) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, "");
      addCell(tr, c.product);
      addCell(tr, "1");
      addCell(tr, String(c.qty));
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintEmptyReturns() {
    var grid = document.getElementById("emptyReturnGrid");
    if (!grid) return;
    var store = readStore();
    (store.emptyReturns || []).forEach(function (c) {
      if (!c || !c.customer) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.customer);
      addCell(tr, String(c.qty) + " " + (c.packing || "Tutorial reel"));
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintBookings() {
    var grid = document.getElementById("bkGrid");
    if (!grid) return;
    var store = readStore();
    (store.bookings || []).forEach(function (c) {
      if (!c || !c.customer) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, c.no || "Practice");
      addCell(tr, "Booking");
      addCell(tr, c.customer);
      addCell(tr, c.product || "Tutorial FG");
      addCell(tr, String(c.qty));
      addCell(tr, String(c.amount || "1000"));
      addCell(tr, "Practice");
      addCell(tr, "—");
      addCell(tr, "Practice");
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintOtherExpenses() {
    var grid = document.getElementById("otherExpenseGrid");
    if (!grid) return;
    var store = readStore();
    (store.otherExpenses || []).forEach(function (c) {
      if (!c || !c.note) return;
      var tr = document.createElement("tr");
      tr.dataset.practice = "1";
      addCell(tr, "Practice");
      addCell(tr, "Practice");
      addCell(tr, c.note);
      addCell(tr, "Practice");
      addCell(tr, String(c.amount));
      addCell(tr, "Practice save — nothing stored");
      var body = grid.querySelector("tbody");
      body.insertBefore(tr, body.firstChild);
    });
  }

  function paintCustomerLedger() {
    var box = document.getElementById("tutorialPracticeLedger");
    var list = document.getElementById("tutorialPracticeNames");
    if (!box || !list) return;
    var store = readStore();
    var rows = [];
    var bill = (store.bills || [])[0];
    rows.push((bill && bill.no) || "TUT-S-1");
    var rec = (store.receipts || [])[0];
    rows.push((rec && rec.note) || "Tutorial receipt");
    var credits = store.creditNotes || [];
    if (credits.length) {
      credits.forEach(function (c) {
        rows.push("Credit note against " + ((c && c.against) || "TUT-S-1"));
      });
    } else {
      rows.push("Credit note against TUT-S-1");
    }
    var money = store.creditNoInv || [];
    if (money.length) {
      money.forEach(function () {
        rows.push("Credit note without inventory");
      });
    } else {
      rows.push("Credit note without inventory");
    }
    list.innerHTML = "";
    rows.forEach(function (label) {
      var li = document.createElement("li");
      li.textContent = label;
      list.appendChild(li);
    });
    box.hidden = false;
    ensureOption(document.getElementById("id_party"), "practice-customer", "Tutorial Customer");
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
    var form = document.getElementById("partyForm") || document.getElementById("productForm") || document.getElementById("packForm") || document.getElementById("purchaseForm") || document.getElementById("bankForm") || document.getElementById("salesForm") || document.getElementById("dispatchForm") || document.getElementById("voucherEntryForm") || document.getElementById("entryForm") || document.getElementById("emptyReturnForm") || document.getElementById("bookingForm") || document.getElementById("otherExpenseForm");
    if (form) {
      form.removeAttribute("action");
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        practiceSave();
      }, true);
    }
    var del = document.getElementById("partyDeleteForm") || document.getElementById("productDeleteForm") || document.getElementById("packDeleteForm") || document.getElementById("purchaseDeleteForm") || document.getElementById("bankDeleteForm") || document.getElementById("billDeleteForm") || document.getElementById("voucherDeleteForm") || document.getElementById("bookingDeleteForm") || document.getElementById("cancelOex");
    if (del) del.removeAttribute("action");
    ensurePrices();
    var voucherRole = phase.getAttribute("data-role");
    if (voucherRole === "receipt" || voucherRole === "payment" || voucherRole === "production") {
      var deadPrint = document.querySelector(".ibar.print.disabled");
      if (deadPrint) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ibar print";
        btn.id = "btnPrint";
        btn.innerHTML = '<span class="ii">PR</span>Print';
        deadPrint.replaceWith(btn);
      }
    }
    if (voucherRole === "receipt" || voucherRole === "payment") keepPracticeBill();
    document.addEventListener("click", function (ev) {
      if (ev.target.closest("#btnSave") && document.getElementById("bookingForm")) {
        ev.preventDefault();
        ev.stopPropagation();
        practiceSave();
        return;
      }
      if (ev.target.closest("#bookingConfirm") || ev.target.closest("#bookingDispatch")) {
        ev.preventDefault();
        ev.stopPropagation();
        showBookingDetail();
        text.textContent = "Do not press Confirm or Dispatch. Those actions are blocked while the cookie is set.";
        return;
      }
      if (ev.target.closest("#expensePay") || ev.target.closest("#expenseCancel")) {
        ev.preventDefault();
        ev.stopPropagation();
        showExpenseActions();
        text.textContent = "Do not press Pay or Cancel. Those buttons move money on a real save, and the lock rejects them anyway.";
        return;
      }
      if (phase.getAttribute("data-role") === "other_expense" && ev.target.closest("#expenseNav a")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Named only. Stay on Other expense. Nothing stored.";
        return;
      }
      if (ev.target.closest("#emptyReturnPrint")) {
        ev.preventDefault();
        ev.stopPropagation();
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
        return;
      }
      var print = ev.target.closest(".ibar.print");
      if (print) {
        ev.preventDefault();
        ev.stopPropagation();
        phase.setAttribute("data-print-kind", "voucher");
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
        return;
      }
      if (ev.target.closest(".print-menu a")) {
        ev.preventDefault();
        ev.stopPropagation();
        var href = ev.target.closest("a").getAttribute("href") || "";
        phase.setAttribute("data-print-kind", href.indexOf("doc=receipt") >= 0 ? "slip" : "voucher");
        showPreview();
        return;
      }
      if (ev.target.closest("#btnAddBank")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Practice bank Tutorial Bank. Nothing stored.";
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
        if (role === "production") {
          text.textContent = "Practice product Tutorial FG. Nothing stored.";
          return;
        }
        text.textContent = (role === "purchase" || role === "purchase_service" || role === "purchase_debit" || role === "purchase_debit_no_inv" || role === "purchase_challan" || role === "purchase_journal_credit")
          ? "Practice supplier Tutorial Supplier. Nothing stored."
          : "Practice customer Tutorial Customer. Nothing stored.";
        return;
      }
      if (phase.getAttribute("data-role") === "production" && ev.target.closest('a[href*="/products/new"]')) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Practice product Tutorial FG. Nothing stored.";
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
        ev.stopImmediatePropagation();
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
        phase.setAttribute("data-print-kind", "voucher");
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
      }
      if (ev.key === "F7") {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        phase.setAttribute("data-print-kind", "slip");
        if (steps[index] && steps[index].check) practiceSave();
        showPreview();
      }
    }, true);
    document.addEventListener("change", function (ev) {
      if (ev.target && ev.target.name === "kindPick" && ev.target.value === "purchase") {
        ev.preventDefault();
        ev.stopPropagation();
        ev.stopImmediatePropagation();
        var sale = document.querySelector('input[name=kindPick][value=sale]');
        if (sale) sale.checked = true;
        text.textContent = "Kind stays Customer.";
        return;
      }
      if (!ev.target || ev.target.name !== "deposit" || ev.target.value !== "bank") return;
      ensureOption(document.getElementById("id_bank"), "practice-bank", "Tutorial Bank");
      phase.setAttribute("data-bank-open", "1");
      phase.setAttribute("data-bank-named", "1");
      if (steps[index] && steps[index].need === "bank") nextBtn.hidden = false;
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
      var link = ev.target.closest("#billNew, #dispatchNew, #voucherNew, #productionNew, #emptyReturnNew, #bookingNew, #otherExpenseNew, a.ibar.new");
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

  function armLedger() {
    var form = document.getElementById("ledgerFilters");
    if (form) {
      var party = document.getElementById("id_party");
      if (party) party.removeAttribute("onchange");
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Show would load a real account. Tutorial Customer is not in this ledger.";
      }, true);
    }
    var finish = document.getElementById("tutorialFinish");
    if (finish) {
      finish.addEventListener("click", function () {
        markDone();
        location.href = phase.getAttribute("data-home") || "/";
      });
    }
    document.addEventListener("click", function (ev) {
      if (ev.target.closest("#ledgerPrint")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "Print stays in this tab. No print URL.";
        return;
      }
      if (ev.target.closest("#ledgerFilters a") || ev.target.closest("#liveLedgerGrid a")) {
        ev.preventDefault();
        ev.stopPropagation();
        text.textContent = "This is the live ledger. Practice names are absent.";
      }
    }, true);
  }

  paintList();
  armTutorialNew();
  if (page === "form") armForm();
  if (page === "list" && phase.getAttribute("data-role") === "packing") armPackingList();
  if (page === "report") armLedger();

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
