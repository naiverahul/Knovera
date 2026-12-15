/* BookingCol — the per-line "Booking" picker on sale and purchase vouchers.

   One searchable select (Lookup pane) next to Product. Options come from
   GET /api/booking/options/ — the server decides which of the party's open
   bookings apply to the picked product (see core/booking_options.py). This
   file only loads, labels and fills them; it never decides applicability.

     BookingCol.load({url, kind, partyId, productId, excludeName, excludeId, params}) -> Promise<option[]>
     BookingCol.fill(select, options, leftOf)   -> first option with qty left (the FIFO default) | null
     BookingCol.attach(select)                  -> Lookup search pane
     BookingCol.selected(select)                -> chosen option | null
     BookingCol.hasOptions(select)              -> boolean (any open booking applies)
*/
(function (global) {
  "use strict";

  var cache = new Map();

  function dmy(iso) {
    var p = String(iso || "").split("-");
    return p.length === 3 ? p[2] + "/" + p[1] + "/" + p[0] : (iso || "");
  }
  function qty(n) { return (Number(n) || 0).toFixed(3); }
  function rate(n) { return (Number(n) || 0).toFixed(2); }

  /* booking no · date · qty left (unit) · rate — same order as the pane columns. */
  function label(o) {
    return o.booking_no + " · " + dmy(o.date) + " · " + qty(o.left) + " " + (o.unit || "") +
      " left · ₹" + rate(o.rate);
  }

  function load(cfg) {
    var extra = new URLSearchParams(cfg.params || {}).toString();
    var key = [cfg.kind, cfg.partyId, cfg.productId, cfg.excludeId || "", extra].join("|");
    if (!cache.has(key)) {
      var qs = new URLSearchParams({party_id: cfg.partyId, product_id: cfg.productId, kind: cfg.kind});
      if (cfg.excludeName && cfg.excludeId) qs.set(cfg.excludeName, cfg.excludeId);
      Object.keys(cfg.params || {}).forEach(function (k) { qs.set(k, cfg.params[k]); });
      cache.set(key, fetch(cfg.url + "?" + qs, {credentials: "same-origin"})
        .then(function (r) { return r.ok ? r.json() : {options: []}; })
        .then(function (d) { return d.options || []; })
        .catch(function () { cache.delete(key); return []; }));
    }
    return cache.get(key);
  }

  function fill(select, options, leftOf) {
    var keep = select.value;
    select._opts = [];
    select.innerHTML = "";
    var blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "— no booking —";
    select.appendChild(blank);
    var first = null;
    (options || []).forEach(function (o) {
      var item = Object.assign({}, o, {left: leftOf ? leftOf(o) : Number(o.remaining) || 0});
      if (item.left <= 0.0005) return;
      select._opts.push(item);
      var opt = document.createElement("option");
      opt.value = item.key;
      opt.textContent = label(item);
      select.appendChild(opt);
      if (!first) first = item;
    });
    select.value = select._opts.some(function (o) { return o.key === keep; }) ? keep : "";
    if (global.Lookup) global.Lookup.sync(select);
    return first;
  }

  function attach(select) {
    if (!global.Lookup || !select) return;
    global.Lookup.attach(select, {
      title: "Booking",
      placeholder: "— no booking —",
      searchHint: "booking no / date",
      hint: "Oldest open booking first (FIFO)",
      columns: [
        {key: "name", label: "Booking", width: "120px"},
        {key: "date", label: "Date", width: "90px", cls: "muted"},
        {key: "left", label: "Qty left", width: "120px", cls: "num"},
        {key: "rate", label: "Rate", width: "85px", cls: "num"},
      ],
      rows: function () {
        return (select._opts || []).map(function (o) {
          return {
            value: o.key, name: o.booking_no, date: dmy(o.date),
            left: qty(o.left) + " " + (o.unit || ""), rate: rate(o.rate),
            search: o.product_code || "",
          };
        });
      },
    });
  }

  function selected(select) {
    if (!select || !select.value) return null;
    return (select._opts || []).find(function (o) { return o.key === select.value; }) || null;
  }

  function hasOptions(select) { return !!(select && select._opts && select._opts.length); }

  global.BookingCol = {
    load: load, fill: fill, attach: attach, selected: selected, hasOptions: hasOptions,
    label: label, dmy: dmy,
  };
})(window);
