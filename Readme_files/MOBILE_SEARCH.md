# Search menu (mobile)

Phone `/app/` pickers (customer, supplier, product) are **not** OS `<select>`s, not the desktop Lookup overlay, and not a naked `<input class="search">`.

Closed control is a **pick** button: name on the left, code under it, chevron on the right. Tap — bottom sheet opens.

In-page list filters (stock, slips, parties, products, invoices, global search, scan slip no) use the **same search bar** chrome: magnifier, field, clear.

```
┌──────────────────────────────────────┐
│ ══                                 ✕ │  ← grabber · title · Cancel
│ Select customer                      │
├──────────────────────────────────────┤
│ ⌕  Customer name or number…       ⊗ │  ← type here
├──────────────────────────────────────┤
│ 4 matches                            │
│ Orflax Polymers Pvt Ltd     C-1042   │  ← highlight = ↑↓
│ Northline Extrusions        C-2218   │
│ Delta Pipe Works            C-0891   │
└──────────────────────────────────────┘
```

Results show **name + number only**. Keys: type to filter, ↑↓, Enter pick, Esc / Cancel / scrim close. Empty list → “No matches” + Clear search. Failed fetch → Retry.

## Wire it (copy this, do not invent another widget)

1. List filter: `searchBarHtml({ id, placeholder, value })` then `bindSearchBar(input, onInput)`.
2. Form picker: `pickHtml({ id, name, code, placeholder })`. Click → `pickParty("customers"|"suppliers", cb, opener)` or `pickProduct(cb, opener)`.
3. Both go through `openSearchMenu` in `core/static/core/mobile/app.js`.
4. Lookups stay `GET /api/mobile/lookups/?kind=&q=`.

Do **not** use a bare `.search` input, Select2, TomSelect, `<datalist>`, or `Lookup.attach` on `/app/`. Tiny enums (unit, category, GST%) may stay as `<select>`. Desktop ERP still uses the overlay — [SEARCH_MENU.md](SEARCH_MENU.md).

Same bar already lives on stock, dispatches, scan fallback, customers, suppliers, products, sales, fetch-dispatch, global search. Same sheet already lives on new dispatch / bill / purchase / receipt / payment / booking / production.

Reference: `core/static/core/mobile/app.js` (`searchBarHtml`, `openSearchMenu`), `core/static/core/mobile/app.css` (`.search-bar`, `.pick`, `.sheet`). Code map: [CONTEXT.md](CONTEXT.md) § Lookup.
