function partyMatches(p){
  if(KIND === "purchase") return p.party_type === "supplier" || p.party_type === "both";
  return p.party_type === "customer" || p.party_type === "both";
}

const partySel = document.getElementById("party");
function fillParties(){
  const keep = partySel.value;
  partySel.innerHTML = '<option value="">— select —</option>';
  PARTIES.filter(partyMatches).forEach(c => {
    const o = document.createElement("option");
    o.value = c.id;
    o.textContent = `${c.name} (${c.code})`;
    partySel.appendChild(o);
  });
  if(keep && Array.from(partySel.options).some(o => o.value === keep)) partySel.value = keep;
  else partySel.value = "";
  if(window.Lookup) Lookup.sync(partySel);
}
function syncKindLabels(){
  const sale = KIND !== "purchase";
  document.getElementById("partyLabel").textContent = sale ? "Customer" : "Supplier";
  document.getElementById("idLabel").textContent = sale ? "Booking ID" : "Order ID";
  document.getElementById("dueLabel").textContent = sale ? "Delivery" : "Required";
  const preview = document.getElementById("bookingNoPreview");
  if(!SEED) preview.value = sale ? NEXT_SALE : NEXT_PO;
}
fillParties();
if (window.Lookup) {
  Lookup.attach(partySel, {
    title: "Party",
    placeholder: "— select —",
    searchHint: "name / code / city / GSTIN",
    columns: [
      {key: "code", label: "Code", width: "130px"},
      {key: "name", label: "Name"},
      {key: "city", label: "City", width: "130px", cls: "muted"},
      {key: "gstin", label: "GSTIN", width: "165px", cls: "muted"},
    ],
    rows: () => Array.from(partySel.options).filter(o => o.value).map(o => {
      const c = PARTY_MAP[o.value] || {};
      return {
        value: o.value,
        code: c.code || "",
        name: c.name || o.textContent.trim(),
        city: c.city || "",
        gstin: c.gstin || "",
      };
    }),
  });
}
document.querySelectorAll("input[name=kindPick]").forEach(el => {
  el.addEventListener("change", () => {
    location.href = NEW_URL + "?mode=" + (el.dataset.mode || (el.value === "purchase" ? MODE_PO : MODE_FULL));
  });
});

const body = document.getElementById("lineBody");
const materialBody = document.getElementById("materialBody");
const quotes = {};
let materialBalances = {};
let materialBalanceError = "";

function productOptionHtml(selected, material){
  const fits = p => (material ? p.fits_material : p.fits_line) || String(p.id) === String(selected);
  return PRODUCTS.filter(fits).map(p =>
    `<option value="${p.id}" ${String(p.id)===String(selected)?"selected":""}>${p.name} (${p.code})</option>`
  ).join("");
}

function attachProductLookup(sel){
  if (!window.Lookup) return;
  Lookup.attach(sel, {
    title: "Product",
    placeholder: "— select product —",
    searchHint: "name / code / HSN / category",
    columns: [
      {key: "code", label: "Code", width: "145px"},
      {key: "name", label: "Product"},
      {key: "cat", label: "Category", width: "140px", cls: "muted"},
      {key: "unit", label: "Unit", width: "60px", cls: "muted"},
    ],
    rows: () => Array.from(sel.options).filter(o => o.value).map(o => {
      const p = PROD_MAP[o.value] || {};
      return {
        value: o.value,
        code: p.code || "",
        name: p.name || o.textContent.trim(),
        cat: p.book_group || p.category__name || "",
        unit: p.unit__code || "",
      };
    }),
  });
}

function lineAmount(tr){
  const q = Number(tr.querySelector(".p-qty").value || 0);
  const r = Number(tr.querySelector(".p-rate").value || 0);
  return q * r;
}

async function loadMaterialBalances(){
  materialBalances = {};
  materialBalanceError = "";
  if(!partySel.value){
    paintMaterialHints();
    paintLineHints();
    paintCustomerBook();
    return;
  }
  const qs = new URLSearchParams({party_id: partySel.value});
  if(KIND === "purchase") qs.set("kind", "purchase");
  if(SEED && SEED.id) qs.set("exclude_booking", SEED.id);
  try {
    const r = await fetch(`${MATERIAL_BALANCES_URL}?${qs}`, {credentials:"same-origin"});
    if(r.ok){
      const d = await r.json();
      (d.materials || []).forEach(row => { materialBalances[String(row.product_id)] = row; });
    } else {
      materialBalanceError = KIND === "purchase"
        ? "Could not load ordered copper."
        : "Could not load booked copper.";
    }
  } catch(e) {
    materialBalanceError = KIND === "purchase"
      ? "Could not load ordered copper."
      : "Could not load booked copper.";
  }
  paintMaterialHints();
  paintLineHints();
  fillMaterialRates();
  fillLineRates();
  paintCustomerBook();
}

function partyBookLabels(){
  if(KIND === "purchase"){
    return {
      emptyPick: "Pick a supplier. Quantity left, last ordered rate and average load here.",
      none: "No previous raw-material order for this supplier.",
      hintPick: "Pick supplier to load qty left, last ordered rate and average",
      hintNone: "No previous supplier order for this material",
      lastWord: "Last ordered",
    };
  }
  return {
    emptyPick: "Pick a customer. Quantity left, last booked rate and average load here.",
    none: "No previous raw-material booking for this customer.",
    hintPick: "Pick customer to load qty left, last booked rate and average",
    hintNone: "No previous customer booking for this material",
    lastWord: "Last booked",
  };
}

function paintCustomerBook(){
  const box = document.getElementById("customerBook");
  if(!box) return;
  const empty = document.getElementById("customerBookEmpty");
  const table = document.getElementById("customerBookTable");
  const bodyEl = document.getElementById("customerBookBody");
  const labels = partyBookLabels();
  if(!partySel.value){
    empty.style.display = "";
    table.style.display = "none";
    empty.textContent = labels.emptyPick;
    return;
  }
  if(materialBalanceError){
    empty.style.display = "";
    table.style.display = "none";
    empty.textContent = materialBalanceError;
    return;
  }
  const rows = Object.values(materialBalances).filter(d => d && d.product_id);
  if(!rows.length){
    empty.style.display = "";
    table.style.display = "none";
    empty.textContent = labels.none;
    return;
  }
  empty.style.display = "none";
  table.style.display = "";
  bodyEl.innerHTML = rows.map(d => {
    const rem = Number(d.remaining || 0);
    const last = Number(d.last_rate || 0);
    const avg = Number(d.average_rate || 0);
    return `<tr>
      <td>${d.name || ""} <span style="color:var(--muted)">${d.code || ""}</span></td>
      <td class="num">${rem.toFixed(3)} ${d.unit || ""}</td>
      <td class="num">${last.toFixed(2)}</td>
      <td class="num">${avg.toFixed(2)}</td>
      <td class="num">${(rem * avg).toFixed(2)}</td>
    </tr>`;
  }).join("");
}

function fillMaterialRates(){
  if(!materialBody) return;
  materialBody.querySelectorAll("tr").forEach(tr => {
    const rateEl = tr.querySelector(".m-rate");
    const pid = tr.querySelector(".m-prod").value;
    const d = materialBalances[String(pid)];
    if(!d || rateEl.value || !(Number(d.last_rate) > 0)) return;
    rateEl.value = Number(d.last_rate).toFixed(2);
    const q = Number(tr.querySelector(".m-qty").value || 0);
    tr.querySelector(".m-amt").textContent = (q * Number(rateEl.value)).toFixed(2);
  });
  renderSummary();
}

function fillLineRates(){
  if(KIND !== "purchase") return;
  body.querySelectorAll("tr").forEach(tr => {
    const rateEl = tr.querySelector(".p-rate");
    const pid = tr.querySelector(".p-prod").value;
    const d = materialBalances[String(pid)];
    if(!d || rateEl.value || !(Number(d.last_rate) > 0)) return;
    rateEl.value = Number(d.last_rate).toFixed(2);
    tr.querySelector(".p-amt").textContent = lineAmount(tr).toFixed(2);
  });
  renderSummary();
}

function paintMaterialHints(){
  if(!materialBody) return;
  const labels = partyBookLabels();
  materialBody.querySelectorAll("tr").forEach(tr => {
    const pid = tr.querySelector(".m-prod").value;
    const d = materialBalances[String(pid)];
    const hint = tr.querySelector(".m-hint");
    hint.className = "m-hint book-stat";
    if(d){
      hint.classList.remove("warn");
      hint.textContent = `Qty left ${Number(d.remaining || 0).toFixed(3)} ${d.unit || ""} · ${labels.lastWord} ₹${Number(d.last_rate || 0).toFixed(2)} · Average ₹${Number(d.average_rate || 0).toFixed(2)}`;
    } else if(pid && !partySel.value){
      hint.classList.add("warn");
      hint.textContent = labels.hintPick;
    } else if(pid && materialBalanceError){
      hint.classList.add("warn");
      hint.textContent = materialBalanceError;
    } else if(pid){
      hint.classList.add("warn");
      hint.textContent = labels.hintNone;
    } else {
      hint.classList.add("warn");
      hint.textContent = "";
    }
  });
}

function paintLineHints(){
  if(KIND !== "purchase") return;
  const labels = partyBookLabels();
  body.querySelectorAll("tr").forEach(tr => {
    const pid = tr.querySelector(".p-prod").value;
    const d = materialBalances[String(pid)];
    const hint = tr.querySelector(".p-hint");
    if(!hint) return;
    hint.className = "p-hint book-stat";
    if(d){
      hint.classList.remove("warn");
      hint.textContent = `Qty left ${Number(d.remaining || 0).toFixed(3)} ${d.unit || ""} · ${labels.lastWord} ₹${Number(d.last_rate || 0).toFixed(2)} · Average ₹${Number(d.average_rate || 0).toFixed(2)}`;
    } else if(pid && !partySel.value){
      hint.classList.add("warn");
      hint.textContent = labels.hintPick;
    } else if(pid && materialBalanceError){
      hint.classList.add("warn");
      hint.textContent = materialBalanceError;
    } else if(pid){
      hint.classList.add("warn");
      hint.textContent = labels.hintNone;
    } else {
      hint.classList.add("warn");
      hint.textContent = "";
    }
  });
}

function addMaterialRow(productId, qty, rate){
  if(!materialBody) return;
  const tr = document.createElement("tr");
  tr.innerHTML = `<td>
      <select class="m-prod"><option value="">— raw material —</option>${productOptionHtml(productId||"", true)}</select>
      <div class="m-hint book-stat warn"></div>
    </td>
    <td><input type="number" class="m-qty num-in" step="0.001" min="0.001" value="${qty||""}"></td>
    <td><input type="number" class="m-rate num-in" step="0.01" min="0" value="${rate||""}"></td>
    <td class="num m-amt">0.00</td>
    <td><button type="button" class="btn secondary small m-del">Remove</button></td>`;
  materialBody.appendChild(tr);
  const paint = () => {
    const q = Number(tr.querySelector(".m-qty").value || 0);
    const r = Number(tr.querySelector(".m-rate").value || 0);
    tr.querySelector(".m-amt").textContent = (q * r).toFixed(2);
    renderSummary();
  };
  tr.querySelector(".m-prod").addEventListener("change", loadMaterialBalances);
  tr.querySelector(".m-qty").addEventListener("input", paint);
  tr.querySelector(".m-rate").addEventListener("input", paint);
  tr.querySelector(".m-del").addEventListener("click", () => {
    tr.remove(); loadMaterialBalances(); renderSummary();
  });
  attachProductLookup(tr.querySelector(".m-prod"));
  paint();
  loadMaterialBalances();
}

function addRow(productId, qty, rate){
  const tr = document.createElement("tr");
  tr.innerHTML = `<td>
      <select class="p-prod"><option value="">— product —</option>${productOptionHtml(productId||"")}</select>
      <div class="p-hint book-stat warn" style="font-size:11px;color:var(--muted);margin-top:2px"></div>
    </td>
    <td><input type="number" class="p-qty num-in" step="0.001" min="0.001" value="${qty||""}"></td>
    <td><input type="number" class="p-rate num-in" step="0.01" min="0" value="${rate||""}"></td>
    <td class="num p-amt">0.00</td>
    <td><button type="button" class="btn secondary small p-del">Remove</button></td>`;
  body.appendChild(tr);
  const prodSel = tr.querySelector(".p-prod");
  const paintAmt = () => {
    tr.querySelector(".p-amt").textContent = lineAmount(tr).toFixed(2);
    renderSummary();
  };
  tr.querySelector(".p-del").addEventListener("click", () => { tr.remove(); renderPos(); renderSummary(); paintLineHints(); });
  prodSel.addEventListener("change", () => {
    loadQuote(tr);
    if(KIND === "purchase"){ fillLineRates(); paintLineHints(); }
  });
  tr.querySelector(".p-qty").addEventListener("input", () => { loadQuote(tr, true); paintAmt(); maybeFillProcQty(); });
  tr.querySelector(".p-rate").addEventListener("input", paintAmt);
  tr.querySelector(".p-rate").addEventListener("focus", () => { tr._focus = true; renderPos(tr); });
  attachProductLookup(prodSel);
  paintAmt();
  if (productId) loadQuote(tr, Boolean(rate));
  if(KIND === "purchase") paintLineHints();
}

async function loadQuote(tr, keepRate){
  const pid = tr.querySelector(".p-prod").value;
  const hint = tr.querySelector(".p-hint");
  if (!pid){
    if(KIND === "purchase") paintLineHints();
    else hint.textContent = "";
    renderPos();
    return;
  }
  const qty = tr.querySelector(".p-qty").value;
  const due = document.getElementById("required_date").value;
  if(KIND !== "purchase") hint.textContent = "Loading…";
  try {
    let url = `${RATE_URL}?product_id=${encodeURIComponent(pid)}`;
    if (qty) url += `&qty=${encodeURIComponent(qty)}`;
    if (due) url += `&required_date=${encodeURIComponent(due)}`;
    const r = await fetch(url, {credentials:"same-origin"});
    const d = await r.json();
    if (!d.ok){
      if(KIND === "purchase") paintLineHints();
      else hint.textContent = d.error || "No quote";
      return;
    }
    quotes[pid] = d;
    const rateEl = tr.querySelector(".p-rate");
    if (!keepRate && !rateEl.value){
      const booked = materialBalances[String(pid)];
      if(KIND === "purchase" && booked && Number(booked.last_rate) > 0){
        rateEl.value = Number(booked.last_rate).toFixed(2);
      } else {
        rateEl.value = d.default_rate;
      }
    }
    if(KIND === "purchase"){
      paintLineHints();
    } else {
      const bits = [];
      if (d.category) bits.push(d.category);
      if (d.unit_cost && Number(d.unit_cost) > 0) bits.push(`cost ₹${d.unit_cost}`);
      bits.push(d.unit);
      hint.textContent = bits.join(" · ");
    }
    tr.querySelector(".p-amt").textContent = lineAmount(tr).toFixed(2);
    renderPos(tr);
    renderSummary();
  } catch (e) {
    if(KIND === "purchase") paintLineHints();
    else hint.textContent = "Could not load rate";
  }
}

function activeRow(){
  return body.querySelector("tr:focus-within") || body.querySelector("tr:last-child");
}

function renderPos(tr){
  tr = tr || activeRow();
  const fg = document.getElementById("fgPanel");
  const rm = document.getElementById("rmPanel");
  const status = document.getElementById("statusLine");
  const insight = document.getElementById("insightLine");
  if(!fg || !rm || !status || !insight) return;
  if (!tr){
    fg.innerHTML = "<h2>Stock position</h2><p style='color:var(--muted)'>Pick a product and qty.</p>";
    return;
  }
  const pid = tr.querySelector(".p-prod").value;
  const d = quotes[pid];
  const p = PROD_MAP[pid] || {};
  const qty = tr.querySelector(".p-qty").value || "0";
  const unit = (d && d.unit) || p.unit__code || "";
  const name = (d && d.name) || p.name || "";
  if (!d){
    fg.innerHTML = "<h2>Stock position</h2><p style='color:var(--muted)'>Pick a product and qty.</p>";
    rm.innerHTML = "<h2>Material availability</h2><p style='color:var(--muted)'>Recipe loads from the product BOM.</p>";
    status.textContent = "";
    insight.textContent = "";
    return;
  }
  fg.innerHTML = `<h2>Stock position</h2>
    <p><b>${name}</b> · ${qty} ${unit}</p>
    <p>Physical stock: <b>${d.on_hand}</b> ${unit}</p>
    <p>Reserved: <b>${d.committed || d.reserved}</b> ${unit}</p>
    <p>Available: <b>${d.available}</b> ${unit}</p>
    <p>From stock: <b>${d.from_stock || 0}</b> ${unit}</p>
    <p>To manufacture: <b>${d.to_manufacture || 0}</b> ${unit}</p>`;
  const mats = d.materials || [];
  if (!mats.length){
    rm.innerHTML = "<h2>Material availability</h2><p style='color:var(--muted)'>No recipe on this product — add BOM on the product master.</p>";
  } else {
    rm.innerHTML = "<h2>Material availability</h2>" + mats.map(m =>
      `<p style="margin-top:10px"><b>${m.name}</b></p>
       <p>Required: <b>${m.required}</b> ${m.unit}</p>
       <p>Available: <b>${m.available}</b> ${m.unit}</p>
       <p>Incoming: <b>${m.incoming}</b> ${m.unit}</p>
       <p>Shortage: <b>${m.shortage}</b> ${m.unit}</p>`
    ).join("");
  }
  const label = d.status_label || "";
  status.innerHTML = d.needs_material ? `<span class="status-warn">Status: ${label}</span>` : `Status: ${label}`;
  insight.textContent = (d.insights || []).slice(0, 3).join(" ");
}

document.getElementById("required_date").addEventListener("change", () => {
  body.querySelectorAll("tr").forEach(tr => { if (tr.querySelector(".p-prod").value) loadQuote(tr, true); });
});
document.getElementById("btnAdd").addEventListener("click", () => addRow(""));
document.getElementById("btnAddMaterial")?.addEventListener("click", () => addMaterialRow(""));
partySel.addEventListener("change", loadMaterialBalances);

const addProc = document.getElementById("addProcessing");
const procBox = document.getElementById("procBox");
addProc.addEventListener("change", () => {
  procBox.style.display = addProc.checked ? "" : "none";
  if (addProc.checked) maybeFillProcQty();
  renderSummary();
});
["proc_qty", "proc_rate", "proc_cost"].forEach(id => {
  const el = document.getElementById(id);
  el.addEventListener("input", () => {
    if (id !== "proc_cost") {
      const q = Number(document.getElementById("proc_qty").value || 0);
      const r = Number(document.getElementById("proc_rate").value || 0);
      const costEl = document.getElementById("proc_cost");
      if (!costEl.dataset.touched) costEl.value = (q * r) ? (q * r).toFixed(2) : "";
    }
    renderSummary();
  });
});
document.getElementById("proc_cost").addEventListener("input", () => {
  document.getElementById("proc_cost").dataset.touched = "1";
});

function lineQtySum(){
  let q = 0;
  body.querySelectorAll("tr").forEach(tr => { q += Number(tr.querySelector(".p-qty").value || 0); });
  return q;
}
function maybeFillProcQty(){
  const qtyEl = document.getElementById("proc_qty");
  if (!addProc.checked) return;
  if (qtyEl.dataset.touched) return;
  const q = lineQtySum();
  if (q > 0) qtyEl.value = q;
  const r = Number(document.getElementById("proc_rate").value || 0);
  const costEl = document.getElementById("proc_cost");
  if (!costEl.dataset.touched) costEl.value = (q * r) ? (q * r).toFixed(2) : "";
}
document.getElementById("proc_qty").addEventListener("input", () => {
  document.getElementById("proc_qty").dataset.touched = "1";
});

function processingCost(){
  if (!addProc.checked) return 0;
  const cost = Number(document.getElementById("proc_cost").value || 0);
  if (cost > 0) return cost;
  const q = Number(document.getElementById("proc_qty").value || 0);
  const r = Number(document.getElementById("proc_rate").value || 0);
  return q * r;
}

function renderSummary(){
  let lines = 0;
  if(materialBody){
    materialBody.querySelectorAll("tr").forEach(tr => {
      lines += Number(tr.querySelector(".m-qty").value || 0)
        * Number(tr.querySelector(".m-rate").value || 0);
    });
  } else {
    body.querySelectorAll("tr").forEach(tr => { lines += lineAmount(tr); });
  }
  const proc = processingCost();
  const f = n => "₹" + n.toFixed(2);
  document.getElementById("sumLines").textContent = f(lines);
  document.getElementById("sumProc").textContent = f(proc);
  document.getElementById("sumTotal").textContent = f(lines + proc);
}

function collectProcessing(){
  if (!addProc.checked) return null;
  const cost = processingCost();
  const desc = document.getElementById("proc_desc").value.trim();
  if (!desc && !cost) return null;
  return {
    description: desc,
    qty: document.getElementById("proc_qty").value || "0",
    rate: document.getElementById("proc_rate").value || "0",
    cost: cost || "0",
  };
}

function collectLines(){
  const lines = [];
  body.querySelectorAll("tr").forEach(tr => {
    const product_id = tr.querySelector(".p-prod").value;
    const qty = tr.querySelector(".p-qty").value;
    const rate = tr.querySelector(".p-rate").value;
    if (product_id && qty) lines.push({product_id, qty, rate: rate || "0"});
  });
  return lines;
}

function collectMaterials(){
  const materials = [];
  if(!materialBody) return materials;
  materialBody.querySelectorAll("tr").forEach(tr => {
    const product_id = tr.querySelector(".m-prod").value;
    const qty = tr.querySelector(".m-qty").value;
    const rate = tr.querySelector(".m-rate").value;
    if(product_id && qty) materials.push({product_id, qty, rate: rate || "0"});
  });
  return materials;
}

async function submit(goPrint){
  const box = document.getElementById("msgBox");
  box.style.display = "none";
  const party_id = partySel.value;
  if (!party_id){ alert("Choose a party."); return; }
  const lines = collectLines();
  const materials = collectMaterials();
  if (!lines.length && !materials.length){ alert("Add at least one raw material or finished product line."); return; }
  const btnSave = document.getElementById("btnSave");
  const btnPrint = document.getElementById("btnSavePrint");
  btnSave.disabled = true;
  if (btnPrint) btnPrint.disabled = true;
  const payload = {
    party_id, kind: KIND, mode: KIND === "purchase" ? MODE_PO : MODE,
    status: "confirmed",
    notes: document.getElementById("notes").value,
    booking_date: document.getElementById("booking_date").value || null,
    required_date: document.getElementById("required_date").value || null,
    lines,
    materials,
    processing: collectProcessing(),
  };
  try {
    const url = UPDATE_URL || CREATE_URL;
    const r = await fetch(url, {
      method: UPDATE_URL ? "PUT" : "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    if (!d.ok){
      box.style.display = "block";
      box.className = "err";
      box.textContent = d.error || "Save failed.";
      btnSave.disabled = false;
      if (btnPrint) btnPrint.disabled = false;
      return;
    }
    if (goPrint) location.href = bookingNamedUrl(BOOKING_PRINT_TPL, d.id);
    else location.href = bookingNamedUrl(BOOKING_EDIT_TPL, d.id);
  } catch (err) {
    box.style.display = "block";
    box.className = "err";
    box.textContent = "Network error — booking not saved.";
    btnSave.disabled = false;
    if (btnPrint) btnPrint.disabled = false;
  }
}
document.getElementById("btnSave").addEventListener("click", () => submit(false));
const btnSavePrint = document.getElementById("btnSavePrint");
if (btnSavePrint) btnSavePrint.addEventListener("click", () => submit(true));

if (SEED) {
  KIND = SEED.kind || KIND;
  syncKindLabels();
  fillParties();
  partySel.value = String(SEED.party_id || "");
  if (window.Lookup) Lookup.sync(partySel);
  document.getElementById("notes").value = SEED.notes || "";
  document.getElementById("required_date").value = SEED.required_date || "";
  (SEED.materials || []).forEach(row => addMaterialRow(row.product_id, row.qty, row.rate));
  (SEED.lines || []).forEach(ln => addRow(ln.product_id, ln.qty, ln.rate));
  if (SEED.processing) {
    addProc.checked = true;
    procBox.style.display = "";
    document.getElementById("proc_desc").value = SEED.processing.description || "";
    document.getElementById("proc_qty").value = SEED.processing.qty || "";
    document.getElementById("proc_rate").value = SEED.processing.rate || "";
    document.getElementById("proc_cost").value = SEED.processing.cost || "";
    document.getElementById("proc_qty").dataset.touched = "1";
    document.getElementById("proc_cost").dataset.touched = "1";
  }
  if (!(SEED.lines || []).length && MODE !== MODE_FULL) addRow(PRESELECT || "");
  if (!(SEED.materials || []).length && MODE === MODE_FULL) addMaterialRow(PRESELECT || "");
} else {
  if(MODE === MODE_FULL) addMaterialRow(PRESELECT || "");
  else addRow(PRESELECT || "");
}
if(MODE === MODE_FULL || KIND === "purchase") loadMaterialBalances();
renderSummary();

document.addEventListener("keydown", e => {
  if (["INPUT","TEXTAREA"].includes(document.activeElement.tagName) && !["F2","F3","F4","F5","F6","Escape"].includes(e.key)) return;
  if (e.key === "Escape") {
    if (document.querySelector(".lk-overlay.open")) return;
    e.preventDefault();
    location.href = LIST_URL;
    return;
  }
  if (e.key === "F2") { e.preventDefault(); location.href = NEW_URL + "?mode=" + MODE; }
  if (e.key === "F3") {
    e.preventDefault();
    location.href = F3_HREF;
  }
  if (BOOKING_DELETABLE) {
    if (e.key === "F4") {
      e.preventDefault();
      const f = document.getElementById("bookingDeleteForm");
      if (f && confirm(DELETE_PROMPT)) f.requestSubmit();
    }
    if (e.key === "F6") { e.preventDefault(); location.href = PRINT_HREF; }
  } else if (!HAS_BOOKING) {
    if (e.key === "F6") { e.preventDefault(); submit(true); }
  }
  if (e.key === "F5" && !READONLY) { e.preventDefault(); submit(false); }
});

if (READONLY) {
  document.querySelectorAll("#bookingForm input, #bookingForm select, #bookingForm textarea, #bookingForm button").forEach(el => {
    if (el.closest(".intac-bar")) return;
    if (el.type === "hidden") return;
    el.disabled = true;
  });
  document.querySelectorAll(".lk-field").forEach(el => el.disabled = true);
}
