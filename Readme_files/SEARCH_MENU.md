# Search menu (Lookup pane)

Desktop overlay. Phone `/app/` uses a bottom-sheet search menu — [MOBILE_SEARCH.md](MOBILE_SEARCH.md).

Master pickers (customer, supplier, product, account, bank) are **not** OS `<select>` dropdowns.

Closed control is a button: current name on the left, `⌕ search` on the right. Click, type a letter, ↓, or F2 — overlay opens.

```
┌──────────────────────────────────────────────────────────┐
│ Account                                      12 rows  Back│  ← dark head
├──────────────────────────────────────────────────────────┤
│ Search name / code / city / GSTIN…                       │  ← type here
├────────────┬─────────────────────┬──────────┬────────────┤
│ Code       │ Name                │ City     │ GSTIN      │
├────────────┼─────────────────────┼──────────┼────────────┤
│ CUST000001 │ RCC                 │          │            │  ← highlight = ↑↓
│ CUST000002 │ UTC ROHIT           │          │            │
│ CUST000003 │ VKS GRG             │          │            │
├──────────────────────────────────────────────────────────┤
│ ↑ ↓ move · Enter pick · Esc back                         │
└──────────────────────────────────────────────────────────┘
```

Keys: type to filter (every word must match), ↑↓ / PgUp PgDn, Enter pick, Esc / Back close. Empty option in the hidden select becomes an italic clear row (All / — Select —).

## Wire it (copy this, do not invent another widget)

1. Keep a real `<select name="…" id="id_…">` in the form so GET/POST still work.
2. Load `core/lookup.css` + `core/lookup.js`.
3. Call `Lookup.attach(select, { title, placeholder, searchHint, columns, rows })`.
4. Pass row JSON from the view (`_party_lookup_payload` / `parties_json`).

Do **not** use Select2, TomSelect, `<datalist>`, or a native dropdown for parties, products, accounts, or banks. Tiny enums (state, city, status, GST%, add/less) may stay as `<select>`.

Customer / supplier reports share one Account picker:

- Markup: `core/templates/core/_account_lookup.html`
- CSS: `_account_lookup_head.html`
- JS: `_account_lookup_js.html`
- Context: `_account_lookup_ctx(parties, placeholder)` in `core/views.py`

Same pattern already lives on stock day book, stock ledger, bill, purchase, dispatch, booking, receipt.

Reference implementation: `core/static/core/lookup.js`, `core/static/core/lookup.css`. Code map: [CONTEXT.md](CONTEXT.md) § Lookup.
