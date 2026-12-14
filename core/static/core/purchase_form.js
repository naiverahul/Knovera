const lines = [];
const chgs = [];
let taxManual = false;
let rp = null;
let editIdx = null;

function money(n){ return (Math.round((Number(n)||0)*100)/100).toFixed(2); }
function rupee(n){
  var x = Math.round((Number(n)||0)*100)/100;
  var sign = x < 0 ? "-" : "";
  return sign + Math.abs(x).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2});
}
function unrupee(s){ return Number(String(s || "").replace(/,/g, "")) || 0; }
function esc(v){ return String(v == null ? "" : v).replace(/"/g, "&quot;"); }
function fromLabel(scope){
  if(scope === "line") return "Vendor";
  if(scope === "product") return "Product";
  if(scope === "global") return "Rate card";
  if(scope === "constant") return "Fixed";
  return "";
}
function lineAmount(qty, rate, disc){
  const g = (Number(qty)||0) * (Number(rate)||0);
  return g * (1 - (Number(disc)||0)/100);
}

function currentPartyId(){ return document.getElementById("id_party")?.value || ""; }

function localDrawn(lineId){
  return lines.filter(l => !l.DELETE && String(l.booking_line) === String(lineId))
    .reduce((s, l) => s + (Number(l.qty) || 0), 0);
}

/* Open purchase-booking lots after this voucher's lines, oldest first.
   Linked lines hit their lot. Unlinked lines still draw FIFO, same as save. */
function openLots(){
  const lots = [];
  STANDING.forEach(b => {
    (b.lines || []).forEach(ln => {
      const rem = Math.max(0, Number(ln.remaining) - localDrawn(ln.id));
      if(rem <= 0) return;
      lots.push({
        id: ln.id,
        product_id: ln.product_id,
        code: ln.code,
        booking_no: b.booking_no,
        remaining: rem,
        booked_rate: ln.booked_rate,
      });
    });
  });
  const need = {};
  lines.filter(l => !l.DELETE && l.product && !l.booking_line && !l.no_booking).forEach(l => {
    const k = String(l.product);
    need[k] = (need[k] || 0) + (Number(l.qty) || 0);
  });
  lots.forEach(lot => {
    const k = String(lot.product_id);
    const n = need[k] || 0;
    if(n <= 0) return;
    const take = Math.min(lot.remaining, n);
    lot.remaining -= take;
    need[k] = n - take;
  });
  return lots.filter(lot => lot.remaining > 0.0000001);
}

/* Oldest booking first. ``firstId`` = the line picked in the Booking column:
   it is drawn first, then the rest in FIFO order. */
function fifoStandingDraws(productId, qty, firstId){
  const draws = [];
  let left = Number(qty) || 0;
  const lots = openLots().filter(lot => String(lot.product_id) === String(productId));
  if(firstId != null){
    const at = lots.findIndex(lot => String(lot.id) === String(firstId));
    if(at > 0) lots.unshift(lots.splice(at, 1)[0]);
  }
  lots.forEach(lot => {
    if(left <= 0) return;
    const take = lot.remaining < left ? lot.remaining : left;
    draws.push({id: lot.id, qty: take, rate: lot.booked_rate});
    left -= take;
  });
  return {draws, leftover: left};
}

/* Booking lines the user agreed to grow; posted as booking_extend on save. */
let TARGETS = [];
const AGREED_EXTEND = new Set(Object.keys(AGREED_EXTEND_POSTED || {}));

function bookingRef(blId){
  for(const b of STANDING){
    for(const ln of (b.lines || [])){
      if(String(ln.id) === String(blId)){
        return {id: ln.id, booking_no: b.booking_no, remaining: Number(ln.remaining) || 0, booked_rate: ln.booked_rate};
      }
    }
  }
  const t = TARGETS.find(x => String(x.id) === String(blId));
  return t ? {id: t.id, booking_no: t.booking_no, remaining: Number(t.remaining) || 0, booked_rate: t.booked_rate} : null;
}

function extendRef(productId, draws){
  if(draws.length) return bookingRef(draws[draws.length - 1].id);
  const t = TARGETS.find(x => x.newest && String(x.product_id) === String(productId));
  return t ? bookingRef(t.id) : null;
}

function confirmExtend(ref, short, unit){
  const q = `${Number(short).toFixed(3)} ${unit}`.trim();
  return confirm(
    `Booking ${ref.booking_no} is short by ${q}.\n\n`
    + `OK = add ${q} to booking ${ref.booking_no} at ₹${money(ref.booked_rate)} (booking grows when you save).\n`
    + `Cancel = keep the extra ${q} as a spot line (no booking).`
  );
}

function bookingExtensions(){
  const drawn = {};
  lines.filter(l => !l.DELETE && l.booking_line).forEach(l => {
    const k = String(l.booking_line);
    drawn[k] = (drawn[k] || 0) + (Number(l.qty) || 0);
  });
  const out = {};
  Object.entries(drawn).forEach(([id, q]) => {
    if(!AGREED_EXTEND.has(id)) return;
    const ref = bookingRef(id);
    if(!ref) return;
    const over = q - ref.remaining;
    if(over > 0.0005) out[id] = over.toFixed(3);
  });
  return out;
}

function liveBalance(pid){
  const server = MATERIAL_BALANCES[String(pid)] || {};
  const known = STANDING.some(b => (b.lines || []).some(ln => String(ln.product_id) === String(pid)));
  if(!known){
    return {
      remaining: Number(server.remaining || 0),
      fifo_rate: Number(server.fifo_rate || 0),
      fifo_qty: Number(server.fifo_qty || 0),
    };
  }
  const lots = openLots().filter(l => String(l.product_id) === String(pid));
  const fifoRate = lots.length ? Number(lots[0].booked_rate) || 0 : 0;
  let fifoQty = 0;
  for(const lot of lots){
    if((Number(lot.booked_rate) || 0) !== fifoRate) break;
    fifoQty += lot.remaining;
  }
  return {
    remaining: lots.reduce((s, l) => s + l.remaining, 0),
    fifo_rate: fifoRate,
    fifo_qty: fifoQty,
  };
}

async function loadStanding(){
  if(!LINKS_BOOKINGS){
    STANDING = [];
    TARGETS = [];
    return;
  }
  STANDING = [];
  TARGETS = [];
  const pid = currentPartyId();
  if(!pid){ paintOrderedCopperHints(); return; }
  try {
    const qs = new URLSearchParams({party_id: pid, kind: "purchase"});
    if(PURCHASE_ID) qs.set("exclude_purchase", PURCHASE_ID);
    const resp = await fetch(`${STANDING_URL}?${qs}`, {credentials: "same-origin"});
    if(resp.ok){
      const d = await resp.json();
      STANDING = d.bookings || [];
      TARGETS = d.targets || [];
    }
  } catch(e) { STANDING = []; TARGETS = []; }
  paintOrderedCopperHints();
}

/* ---- Booking column: entry picker + grid cell ----
   Options (the supplier's open purchase bookings for the picked product) come
   from the server: BOOKING_OPTIONS_URL. Oldest booking is picked by default. */
let STANDING_READY = Promise.resolve();
let bookingSeq = 0;

function bookingSel(){ return document.getElementById("eBooking"); }

function withoutEditLine(fn){
  if(editIdx === null || !lines[editIdx]) return fn();
  const ln = lines[editIdx], was = ln.DELETE;
  ln.DELETE = true;
  try { return fn(); } finally { ln.DELETE = was; }
}

/* Qty left per option once this form's unsaved lines are counted. */
function bookingLeftMap(opts){
  return withoutEditLine(() => {
    const open = {};
    openLots().forEach(l => { open[String(l.id)] = l.remaining; });
    const out = {};
    opts.forEach(o => { out[o.key] = open[String(o.id)] || 0; });
    return out;
  });
}

function applyBookingRate(o){
  if(!o || !document.getElementById("eProduct")?.value) return;
  document.getElementById("eRate").value = money(o.rate);
  syncEntryAmount();
  const hint = document.getElementById("lastRateHint");
  if(hint) hint.textContent = `Booking ${o.booking_no}: ₹${money(o.rate)} — change the rate to override (it is logged).`;
}

async function refreshBookingColumn(opts){
  opts = opts || {};
  const sel = bookingSel();
  if(!sel || !LINKS_BOOKINGS) return;
  const seq = ++bookingSeq;
  await STANDING_READY;
  const pid = currentPartyId();
  const prod = lineKind() === "product" ? document.getElementById("eProduct")?.value : "";
  if(!pid || !prod){
    BookingCol.fill(sel, [], () => 0);
    return;
  }
  const options = await BookingCol.load({
    url: BOOKING_OPTIONS_URL, kind: "purchase", partyId: pid, productId: prod,
    excludeName: "exclude_purchase", excludeId: PURCHASE_ID,
  });
  if(seq !== bookingSeq) return;   // a newer pick superseded this one
  const left = bookingLeftMap(options);
  const first = BookingCol.fill(sel, options, o => left[o.key]);
  if(opts.pick !== undefined && opts.pick !== null) sel.value = opts.pick;   // no such option -> ""
  else sel.value = first ? first.key : "";
  if(window.Lookup) Lookup.sync(sel);
  const chosen = BookingCol.selected(sel);
  if(chosen && opts.applyRate !== false) applyBookingRate(chosen);
}

function lineBookingLabel(ln){
  if(ln.booking_label) return ln.booking_label;
  if(ln.booking_line){
    const ref = bookingRef(ln.booking_line);
    if(ref) return ref.booking_no;
  }
  return (ln.id && BOOKING_LABELS[String(ln.id)]) || "";
}

function fifoOrderedRate(balance){
  if(Number(balance?.remaining) > 0 && Number(balance?.fifo_rate) > 0){
    return Number(balance.fifo_rate);
  }
  return null;
}

function selectedProduct(){
  const pid = document.getElementById("eProduct")?.value;
  return PRODUCTS.find(p => String(p.id) === String(pid)) || null;
}

/* Picked product (and its BOM raw) vs this supplier's open purchase bookings:
   total qty left plus the oldest (FIFO) lot's rate and qty. */
function paintOrderedCopperHints(){
  const product = selectedProduct();
  const hint = document.getElementById("bookedCopperHint");
  const rpHint = document.getElementById("rpBookedCopper");
  let html = materialBalanceError;
  let text = materialBalanceError;
  if(!html && currentPartyId() && product){
    const ids = [String(product.id), ...(product.bom || []).map(r => String(r.product_id))];
    const rows = [...new Set(ids)].filter(pid =>
      MATERIAL_BALANCES[pid] || openLots().some(l => String(l.product_id) === pid)
    ).map(pid => {
      const bal = MATERIAL_BALANCES[pid] || {};
      const p = PRODUCTS.find(x => String(x.id) === pid) || {};
      const live = liveBalance(pid);
      // Next FIFO = the single oldest open PO, not every same-rate lot merged.
      const head = openLots().find(l => String(l.product_id) === pid);
      return {pid, name: bal.name || p.name || pid, code: bal.code || p.code || "",
              unit: bal.unit || p.unit__code || "", remaining: live.remaining,
              booking_no: head ? head.booking_no : "",
              fifo_rate: head ? Number(head.booked_rate) || 0 : live.fifo_rate,
              fifo_qty: head ? head.remaining : live.fifo_qty};
    });
    if(rows.length){
      html = `<h2>This supplier's ordered copper</h2>
        <table class="grid"><thead><tr>
          <th>Material</th><th class="num">Qty left</th>
          <th class="num">Next FIFO ₹</th><th class="num">Next FIFO qty</th><th></th>
        </tr></thead><tbody>${rows.map(r => `<tr>
          <td>${esc(r.name)} <span style="color:var(--muted)">${esc(r.code)}</span></td>
          <td class="num">${r.remaining.toFixed(3)} ${esc(r.unit)}</td>
          <td class="num">${r.booking_no ? `<span style="color:var(--muted)">${esc(r.booking_no)}</span> ` : ""}${r.fifo_rate.toFixed(2)}</td>
          <td class="num">${r.fifo_qty.toFixed(3)} ${esc(r.unit)}</td>
          <td>${(!READONLY && r.fifo_qty > 0) ? `<button type="button" class="btn-mini apply-fifo" data-qty="${r.fifo_qty}" data-rate="${r.fifo_rate}">Apply rate</button>` : ""}</td>
        </tr>`).join("")}</tbody></table>`;
      text = rows.map(r => `${r.name}: qty left ${r.remaining.toFixed(3)} ${r.unit} · next FIFO ${r.booking_no} ₹${money(r.fifo_rate)} × ${r.fifo_qty.toFixed(3)}`).join("<br>");
      if(rows.every(r => r.remaining <= 0)){
        html += `<p style="margin:6px 0 0">No open purchase booking left for this product. Book a new purchase order first.</p>`;
      }
    }
  }
  if(hint){
    hint.style.display = html ? "block" : "none";
    hint.innerHTML = html;
    hint.querySelectorAll(".apply-fifo").forEach(btn => btn.addEventListener("click", () => {
      document.getElementById("eQty").value = Number(btn.dataset.qty).toFixed(3);
      document.getElementById("eRate").value = money(btn.dataset.rate);
      syncEntryAmount();
    }));
  }
  if(rpHint) rpHint.innerHTML = text;
}

async function loadMaterialBalances(){
  if(!LINKS_BOOKINGS){
    MATERIAL_BALANCES = {};
    materialBalanceError = "";
    return;
  }
  MATERIAL_BALANCES = {};
  materialBalanceError = "";
  const pid = currentPartyId();
  if(!pid){ paintOrderedCopperHints(); return; }
  const qs = new URLSearchParams({party_id: pid, kind: "purchase"});
  if(PURCHASE_ID) qs.set("exclude_purchase", PURCHASE_ID);
  try {
    const resp = await fetch(`${MATERIAL_BALANCES_URL}?${qs}`, {credentials:"same-origin"});
    if(resp.ok){
      const data = await resp.json();
      (data.materials || []).forEach(row => {
        MATERIAL_BALANCES[String(row.product_id)] = row;
      });
    } else {
      materialBalanceError = "Could not load ordered copper.";
    }
  } catch(e) {
    MATERIAL_BALANCES = {};
    materialBalanceError = "Could not load ordered copper.";
  }
  paintOrderedCopperHints();
  if(rp && rp.productId && !Number(rp.values?.rod_rate)){
    loadRatePanel(rp.productId);
  } else {
    paintOrderedCopperHints();
  }
}

function bookedRodRate(product){
  const bom = product?.bom || [];
  for(const raw of bom){
    const live = liveBalance(raw.product_id);
    if(live.remaining > 0 && live.fifo_rate > 0) return live.fifo_rate;
  }
  const direct = liveBalance(product?.id);
  if(direct.remaining > 0 && direct.fifo_rate > 0) return direct.fifo_rate;
  const leftover = Object.values(MATERIAL_BALANCES).find(b => {
    const live = liveBalance(b.product_id);
    return live.remaining > 0 && live.fifo_rate > 0;
  });
  return leftover ? liveBalance(leftover.product_id).fifo_rate : null;
}

function regionLabel(r){
  if(r === "local") return "Local";
  if(r === "interstate") return "Interstate";
  return "N/A";
}

function applyPurAccount(fromUser){
  const sel = document.getElementById("id_purchase_account");
  if(!sel) return;
  const acct = PUR_ACCOUNTS.find(x => String(x.id) === String(sel.value));
  const hint = document.getElementById("purAcHint");
  const gstEl = document.getElementById("id_gst_percent");
  if(!acct){
    if(hint) hint.textContent = "";
    return;
  }
  if(hint) hint.textContent = `${acct.tax_type.toUpperCase()} · ${regionLabel(acct.region)}`;
  if(fromUser && gstEl){
    gstEl.value = acct.gst_percent;
    taxManual = false;
    document.getElementById("tax_manual").value = "0";
  }
  recompute();
}

function fillProductSelect(){
  const sel = document.getElementById("eProduct");
  if(!sel) return;
  PRODUCTS.filter(p => p.can_buy || p.in_doc).forEach(p => {  // purchase picker: can_buy only
    const o = document.createElement("option");
    o.value = p.id;
    o.textContent = `${p.name} (${p.code})`;
    o.dataset.hsn = p.hsn_code || "";
    o.dataset.gst = p.gst_percent || "0";
    o.dataset.category = p.category_id || "";
    sel.appendChild(o);
  });
}
function fillPackingSelect(){
  const sel = document.getElementById("ePacking");
  if(!sel) return;
  PACKING.forEach(m => {
    const o = document.createElement("option");
    o.value = m.id;
    o.textContent = `${m.name} (${m.code})`;
    sel.appendChild(o);
  });
}
function lineKind(){
  return document.getElementById("eLineKind")?.value || "product";
}
function setLineKind(kind, clear){
  const sel = document.getElementById("eLineKind");
  if(sel) sel.value = kind;
  const isPack = kind === "packing";
  const prodWrap = document.getElementById("eProductWrap");
  const packWrap = document.getElementById("ePackingWrap");
  if(prodWrap) prodWrap.hidden = isPack;
  if(packWrap) packWrap.hidden = !isPack;
  const bk = bookingSel();   // a packing line has no booking
  if(bk){ bk.disabled = isPack; if(window.Lookup) Lookup.sync(bk); }
  if(!clear) return;
  const prodSel = document.getElementById("eProduct");
  const packSel = document.getElementById("ePacking");
  if(isPack && prodSel){
    prodSel.value = "";
    if(window.Lookup) Lookup.sync(prodSel);
    hideRatePanel();
    const hintEl = document.getElementById("lastRateHint");
    if(hintEl) hintEl.textContent = "";
  }
  if(!isPack && packSel){
    packSel.value = "";
    if(window.Lookup) Lookup.sync(packSel);
  }
}
function fillChargeSelect(){
  const sel = document.getElementById("cAcct");
  if(!sel) return;
  CHARGES.forEach(c => {
    const o = document.createElement("option");
    o.value = c.id;
    o.textContent = c.name;
    o.dataset.percent = c.percent;
    o.dataset.ba = c.before_after;
    o.dataset.al = c.add_less;
    o.dataset.tax = c.is_tax ? "1" : "0";
    sel.appendChild(o);
  });
}

/* Every picker on this voucher opens as a search pane instead of a dropdown.
   Rows are built from the live <option> list so the value always exists. */
function attachLookups(){
  if(!window.Lookup) return;
  const index = arr => { const m = {}; arr.forEach(x => m[String(x.id)] = x); return m; };
  const rowsFor = (sel, map, build) => () => Array.from(sel.options)
    .filter(o => o.value)
    .map(o => build(map[o.value] || {}, o));
  const num = v => (v === null || v === undefined || v === "") ? "" : Number(v).toFixed(2);

  const party = document.getElementById("id_party");
  if(party) Lookup.attach(party, {
    title: "Supplier",
    placeholder: "— select supplier —",
    searchHint: "name / code / city / GSTIN",
    columns: [
      {key:"code", label:"Code", width:"130px"},
      {key:"name", label:"Name"},
      {key:"city", label:"City", width:"130px", cls:"muted"},
      {key:"gstin", label:"GSTIN", width:"165px", cls:"muted"},
    ],
    rows: rowsFor(party, index(SUPPLIERS), (s, o) => ({
      value: o.value, code: s.code || "", name: s.name || o.textContent.trim(),
      city: s.city || "", gstin: s.gstin || "", search: s.address_line1 || "",
    })),
  });

  const against = document.getElementById("id_against_purchase");
  if(SHOW_AGAINST && against) Lookup.attach(against, {
    title: "Original purchase",
    placeholder: "— original purchase —",
    searchHint: "purchase no / supplier bill / date",
    columns: [
      {key:"no", label:"Purchase #", width:"150px"},
      {key:"date", label:"Date", width:"100px"},
      {key:"bill", label:"Supplier Bill #"},
      {key:"amount", label:"Amount", width:"110px", cls:"num muted"},
    ],
    rows: () => {
      const pid = currentPartyId();
      return ORIGINALS
        .filter(p => !pid || String(p.party_id) === String(pid))
        .map(p => {
          const date = (p.purchase_date || "").split("-").reverse().join("/");
          return {
            value: String(p.id), no: p.purchase_no || "", date,
            bill: p.supplier_bill_no || "", amount: num(p.grand_total),
          };
        });
    },
  });

  const purAc = document.getElementById("id_purchase_account");
  if(purAc) Lookup.attach(purAc, {
    title: "Purchase account",
    placeholder: "— select PUR A/c —",
    searchHint: "name / tax type",
    columns: [
      {key:"name", label:"Account"},
      {key:"tax", label:"Tax", width:"90px", cls:"muted"},
      {key:"region", label:"Region", width:"110px", cls:"muted"},
      {key:"gst", label:"GST %", width:"80px", cls:"num muted"},
    ],
    rows: rowsFor(purAc, index(PUR_ACCOUNTS), (a, o) => ({
      value: o.value, name: a.name || o.textContent.trim(),
      tax: (a.tax_type || "").toUpperCase(), region: a.region ? regionLabel(a.region) : "",
      gst: num(a.gst_percent),
    })),
  });

  const prod = document.getElementById("eProduct");
  const pmap = index(PRODUCTS);
  if(prod) Lookup.attach(prod, {
    title: "Product",
    placeholder: "— select product —",
    searchHint: "name / code / HSN / category",
    columns: [
      {key:"code", label:"Code", width:"155px"},
      {key:"name", label:"Product"},
      {key:"cat", label:"Category", width:"120px", cls:"muted"},
      {key:"unit", label:"Unit", width:"70px", cls:"muted"},
      {key:"hsn", label:"HSN", width:"95px", cls:"muted"},
      {key:"gst", label:"GST %", width:"75px", cls:"num muted"},
    ],
    rows: () => Array.from(prod.options)
      .filter(o => o.value)
      .map(o => pmap[o.value])
      .filter(p => p)
      .map(p => ({
        value: String(p.id), code: p.code || "", name: p.name || "",
        cat: p.category__name || "",
        unit: p.unit__code || "", hsn: p.hsn_code || "", gst: num(p.gst_percent),
      })),
  });

  const pack = document.getElementById("ePacking");
  const mmap = index(PACKING);
  if(pack) Lookup.attach(pack, {
    title: "Packing material",
    placeholder: "— select packing —",
    searchHint: "name / code",
    columns: [
      {key:"code", label:"Code", width:"120px"},
      {key:"name", label:"Packing"},
    ],
    rows: rowsFor(pack, mmap, (m, o) => ({
      value: o.value, code: m.code || "", name: m.name || o.textContent.trim(),
    })),
  });

  const chg = document.getElementById("cAcct");
  if(chg) Lookup.attach(chg, {
    title: "Charges account",
    placeholder: "— select —",
    searchHint: "name",
    columns: [
      {key:"name", label:"Charges A/c"},
      {key:"pct", label:"%", width:"70px", cls:"num muted"},
      {key:"ba", label:"B/A Tax", width:"100px", cls:"muted"},
      {key:"al", label:"Add/Less", width:"90px", cls:"muted"},
    ],
    rows: rowsFor(chg, index(CHARGES), (c, o) => ({
      value: o.value, name: c.name || o.textContent.trim(), pct: num(c.percent),
      ba: c.before_after === "after" ? "After Tax" : "Before Tax",
      al: c.add_less === "less" ? "Less" : "Add",
    })),
  });
}

function syncEntryAmount(){
  const amt = lineAmount(
    document.getElementById("eQty")?.value,
    document.getElementById("eRate")?.value,
    document.getElementById("eDisc")?.value
  );
  const el = document.getElementById("eAmt");
  if(el) el.value = money(amt);
}

function rateCalcSubRows(ln){
  const rc = ln.rate_calc;
  if(!rc || !rc.results) return "";
  return rc.results
    .filter(r => r.kind === "input" && r.scope === "line")
    .map(r => `<div class="sub">${esc(r.name)}: <b>${r.value === null ? "err" : Number(r.value).toLocaleString("en-IN", {maximumFractionDigits: 2})}</b>${r.unit ? " " + r.unit : ""} <span class="rp-from vendor">vendor</span></div>`)
    .join("");
}

function lineItemLabel(ln){
  if(ln.packing_material){
    const m = PACKING.find(x => String(x.id) === String(ln.packing_material)) || {};
    return `${m.name || "Packing"} <span style="color:var(--meta);font-size:11px">${m.code||""} packing</span>`;
  }
  const p = PRODUCTS.find(x => String(x.id) === String(ln.product)) || {};
  return `${p.name || ln.product} <span style="color:var(--meta);font-size:11px">${p.code||""}</span>${rateCalcSubRows(ln)}`;
}

function renderLines(){
  const body = document.getElementById("linesBody");
  if(!body) return;
  body.innerHTML = "";
  let tqty = 0;
  let sn = 0;
  lines.forEach((ln, i) => {
    if(ln.DELETE) return;
    sn += 1;
    tqty += Number(ln.qty)||0;
    const tr = document.createElement("tr");
    if(i === editIdx) tr.style.background = "color-mix(in srgb, var(--accent) 10%, var(--bg))";
    const discCell = IS_CHALLAN ? "" : `<td class="num">${money(ln.discount_percent)}</td>`;
    const wt = ln.packing_material ? Number(ln.actual_weight_kg || 0).toFixed(3) : "—";
    tr.innerHTML = `<td>${sn}</td>
      <td>${lineItemLabel(ln)}</td>
      ${LINKS_BOOKINGS ? (() => { const b = lineBookingLabel(ln); return `<td class="bk${b ? "" : " none"}">${b ? esc(b) : "—"}</td>`; })() : ""}
      <td class="num">${Number(ln.qty).toFixed(2)}</td>
      <td class="num">${wt}</td>
      <td class="num">${rupee(ln.rate)}</td>
      ${discCell}
      <td class="num">${rupee(lineAmount(ln.qty, ln.rate, ln.discount_percent))}</td>
      ${READONLY ? "" : `<td style="white-space:nowrap">
        <button type="button" class="row-edit" data-i="${i}" title="Edit this line">✎</button>
        <button type="button" class="row-del" data-i="${i}" title="Remove">✕</button></td>`}`;
    body.appendChild(tr);
  });
  const tQty = document.getElementById("tQty");
  if(tQty) tQty.textContent = tqty.toFixed(2);
  body.querySelectorAll(".row-edit").forEach(btn => {
    btn.addEventListener("click", () => editLine(Number(btn.dataset.i)));
  });
  body.querySelectorAll(".row-del").forEach(btn => {
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.i);
      if(i === editIdx){ editIdx = null; updateAddBtn(); }
      else if(editIdx !== null && !lines[i].id && i < editIdx){ editIdx -= 1; }
      if(lines[i].id){ lines[i].DELETE = true; }
      else { lines.splice(i, 1); }
      renderLines(); recompute(); paintOrderedCopperHints();
    });
  });
}

function updateAddBtn(){
  const btn = document.getElementById("btnAddLine");
  if(btn) btn.textContent = editIdx === null ? "Add ▾" : "Update ✓";
}

function editLine(i){
  const ln = lines[i];
  if(!ln || ln.DELETE) return;
  editIdx = i;
  setLineKind(ln.packing_material ? "packing" : "product", false);
  const prodSel = document.getElementById("eProduct");
  const packSel = document.getElementById("ePacking");
  prodSel.value = ln.product || "";
  if(packSel) packSel.value = ln.packing_material || "";
  if(window.Lookup){
    Lookup.sync(prodSel);
    if(packSel) Lookup.sync(packSel);
  }
  document.getElementById("eDesc").value = ln.description || "";
  document.getElementById("eQty").value = ln.qty || "";
  const wEl = document.getElementById("eWeight");
  if(wEl) wEl.value = ln.actual_weight_kg || "";
  document.getElementById("eRate").value = ln.rate || "";
  document.getElementById("eDisc") && (document.getElementById("eDisc").value = ln.discount_percent || "0");
  document.getElementById("eHsn").value = ln.hsn_code || "";

  const rc = ln.rate_calc;
  if(rc && rc.results && rc.results.length){
    rp = {productId: ln.product, category: rc.category,
          values: Object.assign({}, rc.inputs),
          rows: rc.results.slice(), rate: null, qty: null, errors: {}, seq: 0};
    const rateRow = rp.rows.find(r => r.is_rate);
    rp.rate = rateRow ? rateRow.value : null;
    const qtyRow = rp.rows.find(r => r.is_qty);
    rp.qty = qtyRow ? qtyRow.value : null;
    const p = PRODUCTS.find(x => String(x.id) === String(ln.product)) || {};
    const catEl = document.getElementById("rpCatName");
    if(catEl) catEl.textContent = p.category__name || "";
    renderRatePanel();
  } else {
    hideRatePanel();
  }
  refreshBookingColumn({pick: ln.booking_line ? "line:" + ln.booking_line : "", applyRate: false});
  syncEntryAmount();
  updateAddBtn();
  renderLines();
  document.getElementById("eQty").focus();
}

function renderCharges(){
  const body = document.getElementById("chgBody");
  if(!body) return;
  body.innerHTML = "";
  chgs.forEach((c, i) => {
    if(c.DELETE) return;
    const acct = CHARGES.find(x => String(x.id) === String(c.charge_account)) || {};
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${acct.name || c.charge_account}</td>
      <td class="num">${money(c.percent)}</td>
      <td>${c.before_after === "after" ? "After Tax" : "Before Tax"}</td>
      <td>${c.add_less === "less" ? "Less" : "Add"}</td>
      <td class="num">${rupee(c.amount)}</td>
      ${READONLY ? "" : `<td><button type="button" class="row-del" data-i="${i}">✕</button></td>`}`;
    body.appendChild(tr);
  });
  body.querySelectorAll(".row-del").forEach(btn => {
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.i);
      if(chgs[i].id){ chgs[i].DELETE = true; }
      else { chgs.splice(i, 1); }
      renderCharges(); recompute();
    });
  });
}

function recompute(){
  let purchaseAmt = 0;
  let lineTax = 0;
  lines.forEach(ln => {
    if(ln.DELETE) return;
    const amt = lineAmount(ln.qty, ln.rate, ln.discount_percent);
    purchaseAmt += amt;
    lineTax += amt * (Number(ln.gst_percent)||0) / 100;
  });
  if(AMOUNT_ONLY && purchaseAmt === 0){
    purchaseAmt = Number(document.getElementById("id_declared_amount")?.value) || 0;
  }
  let oBT = 0, oAT = 0, taxChg = 0;

  chgs.forEach(c => {
    if(c.DELETE) return;
    const acct = CHARGES.find(x => String(x.id) === String(c.charge_account)) || {};
    const isTax = acct.is_tax || c.is_tax;
    if(isTax) return;
    let amt = Number(c.amount)||0;
    if(!amt && Number(c.percent)>0){
      amt = purchaseAmt * Number(c.percent) / 100;
      c.amount = money(amt);
    }
    const signed = (c.add_less === "less" ? -1 : 1) * amt;
    if(c.before_after === "after") oAT += signed; else oBT += signed;
  });
  const taxable = purchaseAmt + oBT;
  chgs.forEach(c => {
    if(c.DELETE) return;
    const acct = CHARGES.find(x => String(x.id) === String(c.charge_account)) || {};
    const isTax = acct.is_tax || c.is_tax;
    if(!isTax) return;
    let amt = Number(c.amount)||0;
    if(!amt && Number(c.percent)>0){
      amt = taxable * Number(c.percent) / 100;
      c.amount = money(amt);
    }
    taxChg += (c.add_less === "less" ? -1 : 1) * amt;
  });

  const gstPct = Number(document.getElementById("id_gst_percent")?.value) || 0;
  const acctTax = taxable * gstPct / 100;
  let tax = acctTax + lineTax + taxChg;
  const taxEl = document.getElementById("id_tax_amount");
  if(taxManual && taxEl){
    tax = Number(taxEl.value) || 0;
  } else if(taxEl){
    taxEl.value = money(tax);
  }

  let bill = taxable + tax + oAT;
  let roundAmt = 0;
  const roundEl = document.getElementById("id_round_off");
  if(roundEl && roundEl.checked){
    const rounded = Math.round(bill);
    roundAmt = rounded - bill;
    bill = rounded;
  }
  const setTxt = (id, v) => { const el = document.getElementById(id); if(el) el.textContent = v; };
  setTxt("sPurchase", rupee(purchaseAmt));
  setTxt("sOChgBT", rupee(oBT));
  setTxt("sTaxable", rupee(taxable));
  setTxt("sOChgAT", rupee(oAT));
  setTxt("sRound", rupee(roundAmt));
  setTxt("sBillPre", rupee(taxable + tax + oAT));
  setTxt("sBill", rupee(bill));
  renderCharges();
}

function hideRatePanel(){
  rp = null;
  const panel = document.getElementById("ratePanel");
  if(panel) panel.style.display = "none";
}

function rpPayloadKey(productId, overrides){
  return JSON.stringify({product: productId, overrides: overrides || {}});
}

async function rpEval(productId, overrides){
  const payload = {product: productId, overrides: overrides || {}};
  const key = rpPayloadKey(productId, overrides);
  const samePanel = rp && String(rp.productId) === String(productId);
  if(samePanel && rp.lastEvalKey === key && rp.lastEvalData){
    return rp.lastEvalData;
  }
  if(samePanel && rp.abortCtrl){
    try { rp.abortCtrl.abort(); } catch(e) {}
  }
  const ctrl = new AbortController();
  if(samePanel) rp.abortCtrl = ctrl;
  const resp = await fetch(RATE_EVAL_URL, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
    body: JSON.stringify(payload),
    signal: ctrl.signal,
  });
  const data = await resp.json();
  if(!resp.ok) throw new Error(data.error || "Rate engine error");
  if(rp && String(rp.productId) === String(productId)){
    rp.lastEvalKey = key;
    rp.lastEvalData = data;
  }
  return data;
}

function rpApply(data, rebuild){
  rp.rows = (data.inputs || []).concat(data.results || []);
  rp.rate = data.rate;
  rp.qty = data.qty;
  rp.errors = data.errors || {};
  (data.inputs || []).forEach(r => { if(rp.values[r.code] === undefined) rp.values[r.code] = r.value; });
  if(rebuild) renderRatePanel(); else updateRatePanel();
  if(rp.rate !== null && rp.rate !== undefined){
    document.getElementById("eRate").value = money(rp.rate);
  }
  // Live sheet edits fill Qty like Rate. First load only fills a blank field
  // so a posted qty is not overwritten.
  if(rp.qty !== null && rp.qty !== undefined){
    const el = document.getElementById("eQty");
    if(el && (!rebuild || !Number(el.value))){
      el.value = Number(rp.qty).toFixed(3);
    }
  }
  syncEntryAmount();
}

function rpStatus(){
  const qtyTxt = rp.qty === null || rp.qty === undefined
    ? "Qty typed on the line (no Qty tick on the Rate Sheet)."
    : `Qty = ${Number(rp.qty).toLocaleString("en-IN", {maximumFractionDigits: 3})}`;
  const rateTxt = rp.rate === null || rp.rate === undefined
    ? "No rate row — tick 'Rate' on a formula in the Rate Sheet."
    : `Rate = ${money(rp.rate)}`;
  document.getElementById("rpRate").textContent = `${qtyTxt} · ${rateTxt}`;
  const errs = Object.entries(rp.errors || {});
  document.getElementById("rpErr").textContent = errs.length ? errs.map(([k, v]) => `${k}: ${v}`).join(" · ") : "";
}

function rpFormat(v){
  return v === null || v === undefined ? "err" : Number(v).toLocaleString("en-IN", {maximumFractionDigits: 4});
}

function updateRatePanel(){
  const body = document.getElementById("rpBody");
  if(!body || !rp) return;
  rp.rows.forEach(r => {
    const span = body.querySelector(`[data-res="${r.code}"]`);
    if(span) span.textContent = rpFormat(r.value);
  });
  rpStatus();
}

function renderRatePanel(){
  const panel = document.getElementById("ratePanel");
  const body = document.getElementById("rpBody");
  if(!panel || !body || !rp) return;
  panel.style.display = "";
  body.innerHTML = "";
  rp.rows.forEach(r => {
    const isInput = r.kind === "input";
    const editable = isInput && r.editable;
    const src = fromLabel(r.scope);
    const isVendor = r.scope === "line";
    const valCell = editable
      ? `<input type="number" step="any" class="rp-val" data-code="${esc(r.code)}" value="${r.value === null ? "" : r.value}">`
      : `<span data-res="${esc(r.code)}">${rpFormat(r.value)}</span>`;
    const tr = document.createElement("tr");
    tr.tabIndex = -1;
    if(r.is_rate || r.is_qty) tr.style.background = "var(--table-total-bg)";
    else if(isVendor) tr.style.background = "var(--cr-bg)";
    const formula = isInput ? "—" : (r.expression || "—");
    const tag = r.is_qty ? ' <b style="color:var(--fg)">(qty)</b>' : r.is_rate ? ' <b style="color:var(--fg)">(rate)</b>' : "";
    tr.innerHTML = `
      <td class="rp-from${isVendor ? " vendor" : ""}">${esc(src)}</td>
      <td class="rp-name">${esc(r.name)}${tag}</td>
      <td class="rp-amount">${valCell}</td>
      <td style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;color:var(--muted)">${esc(formula)}</td>
      <td style="color:var(--muted)">${esc(r.unit || "")}</td>`;
    body.appendChild(tr);
  });
  rpStatus();

  let t = null;
  body.querySelectorAll(".rp-val").forEach(inp => {
    inp.addEventListener("input", () => {
      rp.values[inp.dataset.code] = inp.value;
      clearTimeout(t);
      t = setTimeout(async () => {
        const seq = ++rp.seq;
        try {
          const data = await rpEval(rp.productId, rp.values);
          if(rp && seq === rp.seq) rpApply(data);
        } catch(e) {
          if(e && e.name === "AbortError") return;
        }
      }, 350);
    });
  });
}

async function loadRatePanel(productId){
  const p = PRODUCTS.find(x => String(x.id) === String(productId));
  if(!p || !p.category_id){ hideRatePanel(); return; }
  const cat = CATEGORIES.find(c => String(c.id) === String(p.category_id));
  const catEl = document.getElementById("rpCatName");
  if(catEl) catEl.textContent = (cat && cat.name) || p.category__name || "";
  // FIFO ordered copper seeds rod_rate when present (same path as sale entry).
  const seedValues = {};
  const booked = bookedRodRate(p);
  if(booked != null) seedValues.rod_rate = booked;
  rp = {productId: p.id, category: p.category_id, values: seedValues,
        rows: [], rate: null, qty: null, errors: {}, seq: 0,
        lastEvalKey: null, lastEvalData: null, abortCtrl: null};
  try {
    rpApply(await rpEval(p.id, seedValues), true);
  } catch(e) {
    hideRatePanel();
  }
  paintOrderedCopperHints();
}

function loadFromHidden(){
  document.querySelectorAll(".line-form").forEach(div => {
    const product = div.querySelector("[name$='-product']")?.value;
    const packing_material = div.querySelector("[name$='-packing_material']")?.value;
    if(!product && !packing_material && !div.querySelector("[name$='-id']")?.value) return;
    let rateCalc = null;
    try {
      const raw = div.querySelector("[name$='-rate_calc']")?.value || "";
      rateCalc = raw ? JSON.parse(raw) : null;
    } catch(err) { rateCalc = null; }
    lines.push({
      id: div.querySelector("[name$='-id']")?.value || "",
      product,
      packing_material: packing_material || "",
      qty: div.querySelector("[name$='-qty']")?.value || "0",
      actual_weight_kg: div.querySelector("[name$='-actual_weight_kg']")?.value || "0",
      rate: div.querySelector("[name$='-rate']")?.value || "0",
      discount_percent: div.querySelector("[name$='-discount_percent']")?.value || "0",
      description: div.querySelector("[name$='-description']")?.value || "",
      hsn_code: div.querySelector("[name$='-hsn_code']")?.value || "",
      gst_percent: div.querySelector("[name$='-gst_percent']")?.value || "0",
      rate_calc: rateCalc,
      booking_line: div.querySelector("[name$='-booking_line']")?.value || "",
      // A saved product line without a booking stays that way on re-save.
      no_booking: (product && !div.querySelector("[name$='-booking_line']")?.value) ? "1" : "",
      DELETE: false,
    });
  });
  document.querySelectorAll(".chg-form").forEach(div => {
    const charge_account = div.querySelector("[name$='-charge_account']")?.value;
    if(!charge_account && !div.querySelector("[name$='-id']")?.value) return;
    chgs.push({
      id: div.querySelector("[name$='-id']")?.value || "",
      charge_account,
      percent: div.querySelector("[name$='-percent']")?.value || "0",
      before_after: div.querySelector("[name$='-before_after']")?.value || "before",
      add_less: div.querySelector("[name$='-add_less']")?.value || "add",
      amount: div.querySelector("[name$='-amount']")?.value || "0",
      DELETE: false,
    });
  });
}

function writeHidden(){
  const hf = document.getElementById("hiddenForms");
  const activeLines = lines;
  const activeChgs = chgs;
  let html = "";
  html += `<input type="hidden" name="lines-TOTAL_FORMS" value="${activeLines.length}">`;
  html += `<input type="hidden" name="lines-INITIAL_FORMS" value="${activeLines.filter(l=>l.id).length}">`;
  html += `<input type="hidden" name="lines-MIN_NUM_FORMS" value="0">`;
  html += `<input type="hidden" name="lines-MAX_NUM_FORMS" value="1000">`;
  activeLines.forEach((ln, i) => {
    html += `<input type="hidden" name="lines-${i}-id" value="${ln.id||""}">`;
    html += `<input type="hidden" name="lines-${i}-product" value="${ln.product||""}">`;
    html += `<input type="hidden" name="lines-${i}-packing_material" value="${ln.packing_material||""}">`;
    html += `<input type="hidden" name="lines-${i}-qty" value="${ln.qty}">`;
    html += `<input type="hidden" name="lines-${i}-actual_weight_kg" value="${ln.actual_weight_kg||0}">`;
    html += `<input type="hidden" name="lines-${i}-rate" value="${ln.rate}">`;
    html += `<input type="hidden" name="lines-${i}-discount_percent" value="${ln.discount_percent||0}">`;
    html += `<input type="hidden" name="lines-${i}-description" value="${(ln.description||"").replace(/"/g,"&quot;")}">`;
    html += `<input type="hidden" name="lines-${i}-hsn_code" value="${esc(ln.hsn_code||"")}">`;
    html += `<input type="hidden" name="lines-${i}-gst_percent" value="${esc(ln.gst_percent||0)}">`;
    html += `<input type="hidden" name="lines-${i}-rate_calc" value="${esc(ln.rate_calc ? JSON.stringify(ln.rate_calc) : "")}">`;
    html += `<input type="hidden" name="lines-${i}-booking_line" value="${esc(ln.booking_line||"")}">`;
    if(ln.no_booking && !ln.booking_line) html += `<input type="hidden" name="lines-${i}-no_booking" value="on">`;
    if(ln.DELETE) html += `<input type="hidden" name="lines-${i}-DELETE" value="on">`;
  });
  html += `<input type="hidden" name="charges-TOTAL_FORMS" value="${activeChgs.length}">`;
  html += `<input type="hidden" name="charges-INITIAL_FORMS" value="${activeChgs.filter(c=>c.id).length}">`;
  html += `<input type="hidden" name="charges-MIN_NUM_FORMS" value="0">`;
  html += `<input type="hidden" name="charges-MAX_NUM_FORMS" value="1000">`;
  activeChgs.forEach((c, i) => {
    html += `<input type="hidden" name="charges-${i}-id" value="${c.id||""}">`;
    html += `<input type="hidden" name="charges-${i}-charge_account" value="${c.charge_account}">`;
    html += `<input type="hidden" name="charges-${i}-percent" value="${c.percent||0}">`;
    html += `<input type="hidden" name="charges-${i}-before_after" value="${c.before_after}">`;
    html += `<input type="hidden" name="charges-${i}-add_less" value="${c.add_less}">`;
    html += `<input type="hidden" name="charges-${i}-amount" value="${c.amount||0}">`;
    if(c.DELETE) html += `<input type="hidden" name="charges-${i}-DELETE" value="on">`;
  });
  html += `<input type="hidden" name="booking_extend" value="${esc(JSON.stringify(bookingExtensions()))}">`;
  hf.innerHTML = html;
}

document.addEventListener("DOMContentLoaded", () => {
  fillProductSelect();
  fillPackingSelect();
  fillChargeSelect();
  attachLookups();
  setLineKind("product", false);
  loadFromHidden();
  renderLines();
  renderCharges();
  recompute();
  BookingCol.attach(bookingSel());
  STANDING_READY = loadStanding();
  loadMaterialBalances();
  document.getElementById("rpBody")?.addEventListener("mousedown", e => {
    const tr = e.target.closest("#rpBody tr");
    if(!tr || e.target.closest("input,button,select,textarea,label")) return;
    const inp = tr.querySelector(".rp-val");
    if(inp) inp.focus(); else tr.focus();
  });

  ["eQty","eRate","eDisc"].forEach(id => {
    document.getElementById(id)?.addEventListener("input", () => {
      syncEntryAmount();
      if(id === "eQty") paintOrderedCopperHints();
    });
  });
  document.getElementById("eLineKind")?.addEventListener("change", () => {
    setLineKind(lineKind(), true);
    paintOrderedCopperHints();
    refreshBookingColumn();
  });
  document.getElementById("eProduct")?.addEventListener("change", async e => {
    const opt = e.target.selectedOptions[0];
    const hintEl = document.getElementById("lastRateHint");
    if(!opt || !opt.value){
      hideRatePanel();
      if(hintEl) hintEl.textContent = "";
      paintOrderedCopperHints();
      refreshBookingColumn();
      return;
    }
    document.getElementById("eHsn").value = opt.dataset.hsn || "";
    // Default rate: FIFO open PO leftover, else leave blank for vendor typing.
    // Debit notes do not price off a booking.
    const live = LINKS_BOOKINGS ? liveBalance(opt.value) : {remaining: 0, fifo_rate: 0};
    const booked = !LINKS_BOOKINGS ? null : (
      (live.remaining > 0 && live.fifo_rate > 0)
        ? live.fifo_rate
        : fifoOrderedRate(MATERIAL_BALANCES[opt.value])
    );
    if(booked != null) document.getElementById("eRate").value = money(booked);
    if(hintEl) hintEl.textContent = booked != null
      ? `FIFO ordered leftover: ₹${money(booked)}`
      : "";
    syncEntryAmount();
    await loadRatePanel(opt.value);
    paintOrderedCopperHints();
    await refreshBookingColumn();   // default = oldest open PO; its rate lands last
  });
  bookingSel()?.addEventListener("change", () => {
    const o = BookingCol.selected(bookingSel());
    if(o) applyBookingRate(o);
  });
  document.getElementById("ePacking")?.addEventListener("change", () => {
    hideRatePanel();
    const hintEl = document.getElementById("lastRateHint");
    if(hintEl) hintEl.textContent = "";
    paintOrderedCopperHints();
  });
  document.getElementById("cAcct")?.addEventListener("change", e => {
    const opt = e.target.selectedOptions[0];
    if(!opt || !opt.value) return;
    document.getElementById("cPct").value = opt.dataset.percent || "0";
    document.getElementById("cBA").value = opt.dataset.ba || "before";
    document.getElementById("cAL").value = opt.dataset.al || "add";
    // auto amount from % of current purchase amt / taxable
    recompute();
    const pct = Number(opt.dataset.percent)||0;
    if(pct > 0){
      const base = opt.dataset.tax === "1"
        ? unrupee(document.getElementById("sTaxable").textContent)
        : unrupee(document.getElementById("sPurchase").textContent);
      document.getElementById("cAmt").value = money(base * pct / 100);
    }
  });

  document.getElementById("btnAddLine")?.addEventListener("click", () => {
    const kind = lineKind();
    const product = kind === "product" ? document.getElementById("eProduct").value : "";
    const packing_material = kind === "packing" ? (document.getElementById("ePacking")?.value || "") : "";
    const qty = document.getElementById("eQty").value;
    const rate = document.getElementById("eRate").value;
    const actual_weight_kg = document.getElementById("eWeight")?.value || "0";
    if((!product && !packing_material) || !qty){
      alert(kind === "packing"
        ? "Select packing material and enter qty."
        : "Select a product and enter qty.");
      return;
    }
    const usingEngine = product && rp && String(rp.productId) === String(product);
    const disc = document.getElementById("eDisc")?.value || "0";
    const description = document.getElementById("eDesc").value || "";
    const hsn = document.getElementById("eHsn").value || "";
    const calc = usingEngine ? {
      category: rp.category,
      inputs: Object.assign({}, rp.values),
      results: rp.rows.slice(),
    } : null;
    const unit = (PRODUCTS.find(p => String(p.id) === String(product)) || {}).unit__code || "";
    // Booking column: picked PO, or the explicit "— no booking —" while some are open.
    const bsel = bookingSel();
    const chosen = (LINKS_BOOKINGS && product) ? BookingCol.selected(bsel) : null;
    const explicitNone = LINKS_BOOKINGS && !!product && BookingCol.hasOptions(bsel) && !chosen;
    // Blank rate = take the booking's rate; a typed rate that differs is an override (logged on save).
    const rateBlank = rate === "";
    const bookedRate = chosen ? Number(chosen.rate) : null;
    const rateOverride = bookedRate !== null && !rateBlank && Math.abs(Number(rate) - bookedRate) > 0.004;
    const slotRate = d => money(rateBlank ? d.rate : (rateOverride ? rate : d.rate));
    const lineRate = (rateBlank && chosen) ? money(chosen.rate) : rate;
    let split = (LINKS_BOOKINGS && editIdx === null && product && !explicitNone)
      ? fifoStandingDraws(product, qty, chosen ? chosen.id : null) : {draws: [], leftover: 0};
    if(LINKS_BOOKINGS && editIdx === null && product && chosen && !split.draws.length){
      const take = Math.min(Number(chosen.left) || 0, Number(qty) || 0);
      split = {draws: take > 0 ? [{id: chosen.id, qty: take, rate: chosen.rate}] : [], leftover: (Number(qty) || 0) - take};
    }
    if(LINKS_BOOKINGS && editIdx === null && product && split.leftover > 0.0005){
      const ref = extendRef(product, split.draws);
      if(ref && confirmExtend(ref, split.leftover, unit)){
        const last = split.draws[split.draws.length - 1];
        if(last && String(last.id) === String(ref.id)) last.qty += split.leftover;
        else split.draws.push({id: ref.id, qty: split.leftover, rate: ref.booked_rate});
        split.leftover = 0;
        AGREED_EXTEND.add(String(ref.id));
      }
    }
    let keepBooking = "";
    if(editIdx !== null){
      if(chosen) keepBooking = String(chosen.id);
      else if(!explicitNone && String(lines[editIdx].product) === String(product)) keepBooking = lines[editIdx].booking_line || "";
    }
    const noBooking = explicitNone ? "1" : "";
    let editSplit = null;
    if(LINKS_BOOKINGS && keepBooking && product){
      const ref = bookingRef(keepBooking);
      if(ref){
        const others = localDrawn(keepBooking) - (Number(lines[editIdx].qty) || 0);
        const avail = Math.max(0, ref.remaining - others);
        const short = (Number(qty) || 0) - avail;
        if(short > 0.0005){
          if(confirmExtend(ref, short, unit)) AGREED_EXTEND.add(String(keepBooking));
          else editSplit = {avail, short};
        }
      }
    }
    const weightTotal = Number(actual_weight_kg) || 0;
    const qtyTotal = Number(qty) || 0;
    const shareWeight = part => (!weightTotal || !qtyTotal) ? "0" : (weightTotal * part / qtyTotal).toFixed(3);
    if(editSplit){
      const base = {
        product, packing_material: "",
        discount_percent: disc, description, hsn_code: hsn, gst_percent: "0",
        rate_calc: calc, DELETE: false,
      };
      const spot = Object.assign({}, base, {
        id: "", qty: editSplit.short.toFixed(3), rate: lineRate,
        actual_weight_kg: shareWeight(editSplit.short), booking_line: "", no_booking: "1",
      });
      if(editSplit.avail > 0.0005){
        lines[editIdx] = Object.assign({}, base, {
          id: lines[editIdx].id || "", qty: editSplit.avail.toFixed(3), rate: lineRate,
          actual_weight_kg: shareWeight(editSplit.avail), booking_line: keepBooking,
        });
        lines.push(spot);
      } else {
        lines[editIdx] = Object.assign(spot, {id: lines[editIdx].id || "", qty, actual_weight_kg});
      }
      editIdx = null;
      updateAddBtn();
    } else if(split.draws.length){
      split.draws.forEach(d => {
        lines.push({
          id: "", product, packing_material: "",
          qty: Number(d.qty).toFixed(3), rate: slotRate(d),
          actual_weight_kg: shareWeight(d.qty),
          discount_percent: disc, description, hsn_code: hsn, gst_percent: "0",
          rate_calc: null, booking_line: d.id, DELETE: false,
        });
      });
      if(split.leftover > 0.0005){
        lines.push({
          id: "", product, packing_material: "",
          qty: Number(split.leftover).toFixed(3),
          rate: rateBlank ? money(split.draws[split.draws.length - 1].rate) : rate,
          actual_weight_kg: shareWeight(split.leftover),
          discount_percent: disc, description, hsn_code: hsn, gst_percent: "0",
          rate_calc: calc, booking_line: "", no_booking: "1", DELETE: false,
        });
      }
    } else {
      const ln = {
        id: editIdx !== null ? (lines[editIdx].id || "") : "",
        product: packing_material ? "" : product,
        packing_material: packing_material || "",
        qty, rate: lineRate, actual_weight_kg,
        discount_percent: disc, description, hsn_code: hsn, gst_percent: "0",
        rate_calc: calc,
        booking_line: keepBooking,
        no_booking: keepBooking ? "" : noBooking,
        DELETE: false,
      };
      if(editIdx !== null){ lines[editIdx] = ln; editIdx = null; updateAddBtn(); }
      else { lines.push(ln); }
    }
    document.getElementById("eQty").value = "";
    document.getElementById("eRate").value = "";
    if(document.getElementById("eWeight")) document.getElementById("eWeight").value = "";
    if(document.getElementById("eDisc")) document.getElementById("eDisc").value = "0";
    document.getElementById("eAmt").value = "";
    document.getElementById("eDesc").value = "";
    const hintEl = document.getElementById("lastRateHint");
    if(hintEl) hintEl.textContent = "";
    hideRatePanel();
    renderLines(); recompute(); paintOrderedCopperHints();
    refreshBookingColumn({applyRate: false});   // qty left + next FIFO pick after this line
    Lookup.focus(document.getElementById(kind === "packing" ? "ePacking" : "eProduct"));
  });

  document.getElementById("btnAddChg")?.addEventListener("click", () => {
    const charge_account = document.getElementById("cAcct").value;
    if(!charge_account){ alert("Select a charges account."); return; }
    const opt = document.getElementById("cAcct").selectedOptions[0];
    chgs.push({
      id: "",
      charge_account,
      percent: document.getElementById("cPct").value || "0",
      before_after: document.getElementById("cBA").value,
      add_less: document.getElementById("cAL").value,
      amount: document.getElementById("cAmt").value || "0",
      is_tax: opt?.dataset.tax === "1",
      DELETE: false,
    });
    document.getElementById("cAmt").value = "0";
    renderCharges(); recompute();
  });

  document.getElementById("id_round_off")?.addEventListener("change", recompute);
  document.getElementById("id_purchase_account")?.addEventListener("change", () => applyPurAccount(true));
  document.getElementById("id_gst_percent")?.addEventListener("input", () => {
    taxManual = false;
    document.getElementById("tax_manual").value = "0";
    recompute();
  });
  document.getElementById("id_tax_amount")?.addEventListener("input", () => {
    taxManual = true;
    document.getElementById("tax_manual").value = "1";
    recompute();
  });
  applyPurAccount(false);

  function openDetails(){
    const ov = document.getElementById("detailsOverlay");
    const btn = document.getElementById("btnDetails");
    if(!ov) return;
    ov.classList.add("open");
    ov.setAttribute("aria-hidden", "false");
    btn?.classList.add("active");
    const first = ov.querySelector("input:not([type=hidden]), textarea, select");
    if(first && !READONLY) first.focus();
  }
  function closeDetails(){
    const ov = document.getElementById("detailsOverlay");
    const btn = document.getElementById("btnDetails");
    if(!ov) return;
    ov.classList.remove("open");
    ov.setAttribute("aria-hidden", "true");
    btn?.classList.remove("active");
    btn?.focus();
  }
  document.getElementById("btnDetails")?.addEventListener("click", e => {
    e.preventDefault();
    e.stopPropagation();
    const ov = document.getElementById("detailsOverlay");
    if(ov?.classList.contains("open")) closeDetails();
    else openDetails();
  });
  document.getElementById("btnDetailsBack")?.addEventListener("click", e => {
    e.preventDefault();
    closeDetails();
  });
  document.getElementById("btnDetailsDone")?.addEventListener("click", e => {
    e.preventDefault();
    closeDetails();
  });
  document.getElementById("detailsOverlay")?.addEventListener("click", e => {
    if(e.target.id === "detailsOverlay") closeDetails();
  });

  document.getElementById("id_party")?.addEventListener("change", e => {
    const s = SUPPLIERS.find(x => String(x.id) === String(e.target.value));
    const hint = document.getElementById("supplierHint");
    STANDING_READY = loadStanding();
    refreshBookingColumn();
    loadMaterialBalances();
    if(!s){ hint.textContent = ""; return; }
    hint.textContent = [s.code, s.address_line1, s.city, s.gstin].filter(Boolean).join(" · ");
  });

  document.getElementById("purchaseForm")?.addEventListener("submit", e => {
    if(READONLY){ e.preventDefault(); return; }
    const alive = lines.filter(l => !l.DELETE);
    if(SHOW_LINES && !alive.length){
      e.preventDefault();
      alert("Add at least one product or packing line.");
      return;
    }
    if(AMOUNT_ONLY && !alive.length){
      const amt = Number(document.getElementById("id_declared_amount")?.value) || 0;
      if(amt <= 0){
        e.preventDefault();
        alert("Enter an amount.");
        return;
      }
    }
    writeHidden();
  });
  document.getElementById("btnSavePrint")?.addEventListener("click", () => {
    document.getElementById("afterSave").value = "print";
  });
  document.getElementById("id_declared_amount")?.addEventListener("input", recompute);

  function syncProfile(){
    const btn = document.getElementById("btnProfile");
    if(!btn) return;
    const pid = currentPartyId();
    if(!pid){
      btn.style.opacity = ".45";
      btn.style.pointerEvents = "none";
      btn.setAttribute("href", "#");
      return;
    }
    btn.style.opacity = "";
    btn.style.pointerEvents = "";
    btn.setAttribute("href", "/parties/" + pid + "/edit/?type=supplier");
  }
  document.getElementById("id_party")?.addEventListener("change", syncProfile);
  syncProfile();

  document.addEventListener("keydown", e => {
    if(e.key === "Escape"){
      const ov = document.getElementById("detailsOverlay");
      if(ov?.classList.contains("open")){
        e.preventDefault();
        closeDetails();
        return;
      }
      location.href = LIST_HREF;
      return;
    }
    if(e.key === "F2"){ e.preventDefault(); location.href = NEW_HREF; }
    if(PURCHASE_ID && e.key === "F3"){ e.preventDefault(); location.href = EDIT_HREF; }
    if(PURCHASE_ID && e.key === "F4"){
      e.preventDefault();
      const f = document.getElementById("purchaseDeleteForm");
      if(f && confirm(DELETE_PROMPT)) f.requestSubmit();
    }
    if(e.key === "F5" && !READONLY){
      e.preventDefault();
      document.getElementById("purchaseForm").requestSubmit();
    }
    if(e.key === "F6"){
      e.preventDefault();
      if(PURCHASE_ID){
        location.href = PRINT_HREF;
      } else {
        document.getElementById("afterSave").value = "print";
        document.getElementById("purchaseForm").requestSubmit();
      }
    }
  });

  if(READONLY){
    document.querySelectorAll("#purchaseForm input, #purchaseForm select, #purchaseForm textarea").forEach(el => {
      if(el.type === "hidden" || el.closest(".intac-bar")) return;
      el.disabled = true;
    });
    document.querySelectorAll(".lk-field").forEach(el => el.disabled = true);
  }
});
