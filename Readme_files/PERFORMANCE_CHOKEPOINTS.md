# Performance choke points

Scan date: 2026-09-04. Read-only audit of Django views, models, reports, templates, and client JS. No runtime profiler attached — rankings come from code complexity and call graphs.

**Why the whole app feels slow:** derived stock, party balance, and booking remainder are Python properties that fire SQL (or rebuild ledgers in RAM) on every access. Almost every list dumps the full table into HTML. Every authenticated page also pays a chrome tax (inline CSS, three DB-touching context processors, a huge nav). Daily voucher screens then embed the entire product/party catalog as JSON and rebuild a Lookup table of every match on each keystroke.

Notation: `P` = parties, `S` = SKUs, `L` = stock-ledger rows, `B` = bills, `K` = booking lines, `D` = open booking draws.

---

## Root patterns (amplify every screen)

| # | Pattern | Complexity | Why it spreads |
|---|---------|------------|----------------|
| P1 | `Product.stock_qty` / `on_hand` → `ledger_rows.aggregate(Sum)` | **O(1 query) per access** | Template `{{ p.stock_qty }}`, dashboard loops, reports, gate, API, admin `list_display` |
| P2 | `Party.current_balance` → full `ledger_rows()` in Python | **O(bills+purchases+vouchers) per party** | Dashboard AR/AP, party list, mobile home. Prefetch loads related rows but still walks them in Python |
| P3 | `BookingLine.drawn_qty()` uses `.aggregate()` | **O(2 queries) per line** | `.aggregate()` **ignores** `prefetch_related`. Prefetch of `bill_draws`/`purchase_draws` is wasted |
| P4 | Unbounded lists; pagination only in expenses | **O(table) HTML** | Party, product, purchase, voucher, most reports. Soft caps `[:300]`/`[:500]`/`[:2000]` elsewhere |
| P5 | Forms dump full catalogs as JSON + `<option>`s | **O(S+P) payload + DOM** | Bill, purchase, booking, production, dispatch, factory stock, reports |
| P6 | Lookup `paint()` builds a DOM row per match | **O(matches) DOM/keystroke** | Empty query = entire catalog. No virtualization, no cap |
| P7 | Stock maps built by iterating ledger in Python | **O(L)** | `stock_reports._qty_maps`, factory `build._collect`, aging FIFO lots |
| P8 | Every request: notifications COUNT + CompanyProfile + access + optional session write | **O(3–4 extra queries)** | Context processors + middleware. No request cache on `CompanyProfile.get()` |

---

## Critical

### 1. Dashboard AR/AP rebuilds every party ledger

- **Where:** `core/views.py` `_receivables_payables` 162–175; `core/models.py` `Party.ledger_rows` 680–752, `current_balance` 749–752
- **Also:** `core/mobile.py` 109–120 (same loop on mobile home)
- **What:** Prefetch all bills/purchases/vouchers for every active party, then `party.current_balance` rebuilds a unified ledger in Python (sort + running balance) and takes the last row.
- **Complexity:** **O(P × (B_p + purchases_p + vouchers_p))** CPU and RAM on **every dashboard hit**. Query count is bounded by prefetch, but memory and Python walk scale with all AR/AP history.
- **Logic:** Balance is a derived running total, not a SQL `SUM`. Date filters in `ledger_rows` apply **after** loading all docs.

### 2. Dashboard stock value + low stock = one aggregate per SKU

- **Where:** `core/views.py` `dashboard` 186–187, 234–241; `core/models.py` `stock_qty`/`on_hand` 297–325
- **What:** `sum(p.on_hand * p.sale_rate for p in finished)` over all active products. Low-stock walks up to 500 products, each calling `on_hand` **twice** (compare + append).
- **Complexity:** **O(S) SQL aggregates** (up to **~S + 1000** queries on one page) plus the AR/AP walk in (1).
- **Extra on same view:** cost snapshot 222–233 calls `on_hand` + `average_raw_cost` + `latest_purchase` per raw; monthly charts scan bill/purchase history (`_monthly_chart` 146–159).

### 3. Party list: balance per row, no pagination

- **Where:** `core/views.py` `party_list` 261–297; template `core/templates/core/party_list.html`
- **What:** `parties = [(p, p.current_balance) for p in qs]` with only type/search filters. No `Paginator`. Search uses `icontains` on name/code/address/mobile/phone/city.
- **Complexity:** **O(P_filtered × ledger size)** — worst list in the masters. Grows without bound as customers/suppliers accumulate.

### 4. Product list: `stock_qty` per row, no pagination

- **Where:** `core/views.py` `product_list` 405–412; `core/templates/core/product_list.html:29`
- **What:** Renders every product. Template `{{ p.stock_qty }}` fires one ledger `SUM` per row.
- **Complexity:** **O(S) queries + O(S) HTML**. Client `data-filter` then scans `tr.textContent` on each keystroke (`base.html` 1009–1018).

### 5. `BookingLine.drawn_qty` / `remaining_qty` always hit SQL

- **Where:** `core/models.py` 1902–1915
- **What:** `self.bill_draws.all().aggregate(Sum("units"))` and same for `purchase_draws`. Prefetch cache is skipped because `.aggregate()` goes to the database.
- **Complexity:** **O(2K) queries** wherever remaining qty is needed, even after `prefetch_related("bill_draws", "purchase_draws")`.
- **Callers:** `Booking.ledger_rows` (up to 2000 lines → **~4000 queries**), `standing_for`, `refresh_status_ids` (remaining **twice** per line → **O(4K)**), `booking_position.remaining_sale_rows` / `incoming_map`, booking list `product_state`.

### 6. Booking list: `product_state` per distinct SKU

- **Where:** `core/views.py` `_booking_line_rows` 1947–1982, `booking_list` 1986–2021 (`qs[:500]`); `core/booking_position.py` `product_state` 240–325, `materials_for` 193–237, `manufacturing_demand` 130–176
- **What:** For each unique product on up to 500 bookings: `on_hand` aggregate, remaining sale rows (aggregates per open line), then `materials_for` which calls **global** `manufacturing_demand()` (all committed sale lines × `on_hand` per FG) plus `committed_map` / `incoming_map` / per-raw `on_hand`. Then `_booking_line_rows` may call `materials_for` **again** per line with `to_manufacture > 0`.
- **Complexity:** **O(unique SKUs × open lines × BOM raws)** queries. Nested: `product_state` → `materials_for` → `manufacturing_demand` → `remaining_sale_rows` → `drawn_qty`. Worst interactive list page.

### 7. Stock report: 3 queries per product

- **Where:** `core/views.py` `report_stock` 3435–3456
- **What:** Per active product: machine production `aggregate`, manual production `aggregate`, then `stock_qty`.
- **Complexity:** **O(3S) queries**, full catalog, no pagination.

### 8. `Party.outstanding_bills`: aggregate per bill/purchase

- **Where:** `core/models.py` 754–820; used from voucher/receipt UI (`views.py` ~913)
- **What:** For every non-credit sales bill, `voucher_adjusts.aggregate(Sum)`. Same per payable purchase, plus a legacy text `bill_no` lookup when adjust is zero.
- **Complexity:** **O(open bills + open purchases) queries** when opening a receipt/payment for a busy party.

### 9. Bill form: full catalog + unit costs + Lookup DOM

- **Where:** `core/views.py` 1742–1798; `core/costing.py` `unit_costs_for` 118–120, `bom_unit_cost` 31–38; `core/templates/core/bill_form.html` `PRODUCTS` ~351, `fillProductSelect` 384–397, Lookup attach ~529; `core/static/core/lookup.js` `paint` 173–208
- **What:** Loads every active product with BOM + price history, computes `unit_cost` per SKU (`average_raw_cost` aggregate **per BOM raw** — `.aggregate()` ignores prefetch), dumps products + customers as JSON. JS creates one `<option>` per product, then Lookup rebuilds a `<tr>` for every match on each keystroke. Repeated `PRODUCTS.find` is **O(S)** per line op.
- **Complexity:** TTFB **O(S × BOM depth)** SQL; HTML **O(S+P)**; open picker **O(S) DOM**. Same pattern on **purchase form** (`views.py` 1083–1123, `purchase_form.html`).

### 10. Mobile shell always loads Chart.js + jsQR

- **Where:** `core/templates/core/mobile/app.html` 33–36
- **What:** Every `/app/` boot parses `chart.umd.js` (~201KB) and `jsQR.js` (~251KB) even on routes that never chart or scan.
- **Complexity:** ~450KB parse/compile before first interaction. Independent of DB size — whole-app feel on phones.

---

## High

### 11. Negative stock / loss / cost-margin reports loop the catalog

- **Where:** `views.py` `report_negative_stock` 3460–3475 (**O(S)** `stock_qty`); `report_loss` 3697–3715 (production aggregate + BOM sum per product); `report_cost_margin` 3719–3740 (`unit_cost` + `average_raw_cost` + `bom_unit_cost` + `exists()` + `on_hand` per product)
- **Complexity:** Cost-margin **O(S × (1 + BOM raws))** aggregates. `price_history.exists()` / `bom_lines.exists()` extra queries even with prefetch.

### 12. Unbounded purchase + voucher lists

- **Where:** `views.py` `purchase_list` 969–980; `voucher_list` 644–660
- **What:** No date default, no `[:N]`, no paginator. Debit purchases also prefetch all lines.
- **Complexity:** **O(all purchases / all receipts-or-payments)** HTML. Bills are capped `[:300]` (1595–1605) — still a large page, not real pagination.

### 13. Booking ledger report

- **Where:** `models.py` `Booking.ledger_rows` 1513–1554
- **What:** Prefetches draws then calls `drawn_qty()` / `remaining_qty()` per line (see #5). Cap `[:2000]`.
- **Complexity:** **O(4000) queries** worst case.

### 14. `standing_for` + `refresh_status_ids`

- **Where:** `models.py` 1592–1630, 1680–1689
- **What:** Standing bookings for bill/purchase forms: `remaining_qty()` per line. After save, status refresh calls `remaining_qty()` **twice** per line (leftover + drawn).
- **Complexity:** **O(2K)** then **O(4K)** aggregates on voucher save.

### 15. Material dashboard nested `product_state`

- **Where:** `booking_position.py` `material_dashboard` 328–383
- **What:** `product_state` for the raw, global `manufacturing_demand`, then `product_state(fg)` for every BOM parent, then again in a loop for extra bookings.
- **Complexity:** **O(dependents × open lines)** — nested product_state.

### 16. Gate scan: stock query + ledger writes inside one transaction

- **Where:** `models.py` `Dispatch.gate_scan` 1277–1316
- **What:** Per line: `line.product.on_hand` aggregate, ledger insert, BOM consumption inserts. Transaction held across all lines + `Booking.fulfill_for_dispatch`.
- **Complexity:** **O(lines + BOM explosions)** queries while row locks held. Gate UI also polls `BarcodeDetector` every 700ms (`gate_scan.html`).

### 17. AR reports load all open invoices into Python

- **Where:** `core/ar_reports.py` `load_invoice_rows` 166–247; receipt/adjust maps 84–111 are batched (good), but the bill walk is unbounded
- **What:** Every non-cash customer bill with `bill_date <= as_of`. Auto-adjust then walks leftover receipts per party in Python.
- **Complexity:** **O(B_open)** memory/CPU per AR report. `neighbors()` 29–37 materializes **all customer ids** to find prev/next.

### 18. Factory stock `build` scans ledger twice (current + previous window)

- **Where:** `core/factory_stock.py` `build` 556–674, `_collect` 328–364
- **What:** Loads all active products + BOM/price prefetch; iterates **all ledger rows up to `date_to`** grouping opening vs period in Python; `include_previous=True` recursively `build(..., include_previous=False)`. Extra Python sums over purchase/dispatch/credit lines (`_voucher_*` 280–321). View also embeds full `products_json` (views.py 3662–3679). Template rebuilds tables via `innerHTML` (`factory_stock.html`).
- **Complexity:** **O(S + 2L)** I/O plus voucher-line walks. Heavy dashboard.

### 19. Stock reports: full ledger iterator + aging FIFO

- **Where:** `core/stock_reports.py` `_qty_maps` 109–133; `aging_report` 499–549; `day_book` ~list `[:3000]`
- **What:** Iterator over ledger for all in-scope products (better than per-SKU aggregate, but still **O(L)**). Aging keeps every move then FIFO-depletes lots in Python.
- **Complexity:** **O(L)** I/O + **O(moves per SKU)** FIFO. Missing index on `StockLedger.reason` (only `(product, created_at)` at models.py 854–856).

### 20. Production + dispatch forms annotate stock over the join

- **Where:** `views.py` `_production_product_meta` 1232–1265; dispatch form 1505–1536
- **What:** `annotate(Sum("ledger_rows__delta_*"))` across **all** active products — one fat join, then JSON of catalog + BOM. Good vs N+1, still **O(S × ledger)** join cost and **O(S)** payload every form open.

### 21. Product form: all products as BOM options + JSON

- **Where:** `views.py` 425–466; formset `raw_material.queryset = Product.objects.filter(is_active=True)` per extra form
- **Complexity:** Duplicate catalog in queryset + JSON. Rate-category variables prefetched (482) — OK.

### 22. Booking form embeds all parties + products; `next_booking_no` twice

- **Where:** `views.py` 2047–2071; `models.py` `next_booking_no` 1473–1487 (Python max over `booking_no__startswith`)
- **Complexity:** **O(P+S)** JSON; number series is **O(bookings this month)** in Python, not `MAX`.

### 23. API gate + booking payloads

- **Where:** `core/api.py` `_stock_impact_rows` 88–111 (`product.on_hand` per line); booking payload ~280–308 (`drawn_qty`/`remaining_qty`/`on_hand` without summing prefetched draws)
- **Complexity:** **O(lines)** aggregates on hot paths (PWA gate, booking JSON).

### 24. Django admin Product `stock_qty` column

- **Where:** `core/admin.py` 114–116; EntryBatch `total_units`/`total_kg` 905–911
- **Complexity:** **O(page size)** aggregates per admin changelist.

### 25. Party ledger page loads full history then slices

- **Where:** `views.py` `party_ledger` 390–401
- **What:** `ledger_rows(date_from=None, date_to=date_to)` then `visible = [r for r in rows if r["date"] >= date_from]`.
- **Complexity:** **O(all docs for party)** even for a short window. Needed for running balance — but should be SQL opening + period.

### 26. Lookup widget + dual payload on reports

- **Where:** `lookup.js` 173–208; report templates (`report_sales_product.html`, `report_purchase_product.html`, `report_stock_ledger.html`, `report_booking_ledger.html`, `report_stock_day_book.html`) ship hidden `<select>` **and** `products_json`/`parties_json`
- **Complexity:** Payload ×2; empty search paints **O(S)** or **O(P)** rows. `setActive` toggles class on **all** visible `<tr>`s.

### 27. Chrome: inline CSS + mega nav on every desktop page

- **Where:** `core/templates/core/base.html` `<style>` 17–635 (~26KB uncacheable); menus/toolbar ~639–938; scripts 953–1038 (no `defer`)
- **What:** Design system inlined so it cannot be cached across routes. Dense `{% url %}` + `access_keys` membership tests every render.
- **Complexity:** Template CPU + large DOM before page content. Makes **every** screen feel heavy even when the view is cheap.

### 28. Chart.js on dashboard / expense / sales report

- **Where:** `dashboard.html`, `expense_dashboard.html` (six chart instances), `report_sales.html`; static `core/static/core/chart.umd.js` ~201KB
- **Complexity:** Parse + layout after already-expensive views (#1–2).

---

## Medium

### 29. Context processors + middleware (every authenticated request)

- **Where:** `core/context_processors.py` notifications COUNT 3–16; `access` 19–24 (`UserAccess` once per request, cached on user); `branding` 27–48 (`CompanyProfile.get()` 516–518 = `objects.first()` **or create**, plus two `stat()` on mobile CSS/JS)
- **Where:** `core/middleware.py` `ActiveSessionMiddleware` 28–52 (UPDATE `UserSession` every 120s, dirties session)
- **Complexity:** **+3 queries + disk stat** on every HTML page. `CompanyProfile.get()` is not cached.

### 30. `DEBUG` defaults on; no `CACHES`; no `CONN_MAX_AGE`

- **Where:** `stockflow/settings.py` `DEBUG = ... "1"` 35; `DATABASES` 135–144 (no persistent connections); `CACHES` only mentioned in a comment 255–256 (Django locmem default)
- **What:** Debug template recompilation, extra instrumentation, new Postgres connection per request. Login throttle counters are per-worker without shared cache.

### 31. Soft caps instead of pagination

- Bills `[:300]`, bookings `[:500]`, production `[:300]`, dispatch report `[:500]`, sales/purchase reports `[:2000]`/`[:800]`/`[:1200]`, day book `[:3000]`, pending slips unbounded (`views.py` 3777–3781)
- **Complexity:** Still large HTML; deep history invisible without a pager.

### 32. Sales / purchase report builders

- **Where:** `core/sales_reports.py`, `core/purchase_reports.py` — pull lines into Python and sum; `_line_qty` may hit `obj.lines.all()` (`purchase_reports.py` 156, 217)
- **Complexity:** **O(rows)** ORM + in-memory aggregation. Caps hide unbounded growth but keep big pages.

### 33. Costing used inside loops

- **Where:** `costing.py` `average_raw_cost` 17–28 (aggregate); `bom_unit_cost` 31–38 (one aggregate per raw); `unit_cost` 41–46; `latest_purchase` 49–79 (PurchaseLine lookup)
- **Logic:** Recurses BOM in Python; no batched WAC map. Bill form and cost-margin pay this in a tight loop.

### 34. Rate engine on booking quote / product_state insights

- **Where:** `booking_position._rate_sheet` 179–190; `costing.rate_engine_rate`; `rate_engine.full_eval` (simpleeval over category formulas)
- **Complexity:** Per-product formula eval is CPU-small vs SQL, but `booking_quote` also calls `product_state` (see #6).

### 35. `Product.next_code` / `Party` code series

- **Where:** `models.py` 239–258 (and similar Party ~601)
- **What:** Pulls all codes with prefix, max in Python, then `exists()` loop.
- **Complexity:** **O(S)** on new-product form. Fine until catalogs are huge.

### 36. `icontains` party search

- **Where:** `views.py` 273–287
- **Complexity:** Sequential scan on name/code/address/mobile/phone/city. No trigram/GIN.

### 37. Duplicate catalog in ModelForms

- **Where:** `core/forms.py` party/product querysets 111, 316, 433, 460, 511 — native `<select>` of all parties/products **plus** JSON Lookup payloads on the same pages.

### 38. Expense dashboard KPIs

- **Where:** `core/expense.py` `dashboard_kpis` 529–567
- **Complexity:** Many separate `.count()` / `.aggregate()` / category scans (chatty, not N+1). Expense lists **are** paginated (`expense_views.py` 75) — the exception.

### 39. Receipt form injects outstanding rows

- **Where:** `receipt_form.html` `loadBillsForParty` — DOM grows with every open bill (#8 on the server).

### 40. Dispatch print QR encode on request

- **Where:** `views.py` `_qr_data_uri` 1540–1546, `dispatch_print` 1549–1557
- **Complexity:** CPU encode PNG every print. Small vs DB issues.

### 41. `BillLine.unit_cost` property (live costing)

- **Where:** `models.py` 3682–3688 — if a template/print path touches it, **O(BOM)** aggregates per line (booking_detail uses stored `BookingLine.unit_cost` field — OK).

### 42. Factory / material pages embed product JSON again

- Same as P5. `material_dashboard.html`, `factory_stock.html` 481+.

---

## Low (scale / ops)

### 43. Monthly TruncMonth charts

- `views.py` 191–194 — single annotated query but table-scan of all bills/purchases in the window. Fine until registers are huge. Needs `(bill_date)` already partly indexed (`bill_date_recent`).

### 44. Production list `[:300]` with annotate

- Acceptable cap; still not a pager.

### 45. Missing indexes (query shape vs schema)

| Table | Used as | Indexed? |
|-------|---------|----------|
| `StockLedger` | `product` + `created_at` | Yes `(product, created_at)` |
| `StockLedger.reason` | dashboard today, loss, stock report filters | **No** |
| `StockLedger.created_at` alone (date range, factory `_collect`) | period scans | Only as second column of product index — **weak for global date scans** |
| `Booking` `booking_date`, `status`, `kind`, `party` | list + remaining_sale_rows | **No** Meta indexes (`models.py` 1460–1461) |
| `BookingLine.product` | remaining rows / reserved map | FK only |
| `Party` city/name search | `icontains` | **No** (unique `code` only) |
| `Purchase` party+date | party ledger | type+date index only (`pur_type_date_recent`) |
| Notifications `(is_read, kind)` | every page COUNT | Separate `db_index` on each field, **no composite** |

### 46. Code-generation `while exists()` loops

- Product/booking/bill number helpers: rare on GET, not the visible slowness.

### 47. No HTMX / Select2 / virtualized lists

- Custom Lookup is the autocomplete. Architecture choice, not a bug — but it is the client choke (P6).

---

## Screen map (what users feel)

| Screen | Dominant choke | Severity |
|--------|----------------|----------|
| Dashboard / mobile home | #1 AR/AP Python ledgers + #2 stock N+1 + Chart.js | Critical |
| Customers / suppliers | #3 `current_balance` × all rows | Critical |
| Products | #4 `stock_qty` × all rows | Critical |
| New/edit sales invoice | #9 catalog JSON + costing + Lookup paint | Critical |
| New/edit purchase | Same as bill (no unit_cost loop, still full JSON) | Critical |
| Bookings list / detail | #6 nested `product_state` | Critical |
| Stock report | #7 3q/SKU | Critical |
| Receipt / payment | #8 outstanding aggregates | Critical |
| Mobile PWA boot | #10 Chart + jsQR always | Critical |
| Factory stock | #18 2× ledger scan | High |
| Material board | #15 nested product_state | High |
| AR / aging / GST reports | #17 unbounded invoice load | High |
| Loss / margin / negative stock | #11 catalog loops | High |
| Purchase / voucher registers | #12 unbounded HTML | High |
| Gate scan | #16 long transaction + camera poll | High |
| **Every desktop page** | #27 inline CSS/nav + #29 processors | High (baseline) |

---

## Complexity growth (what gets worse as data grows)

```
Dashboard time    ≈  O(P × party_docs) + O(S) aggregates
Party list        ≈  O(P × party_docs)
Product list      ≈  O(S) aggregates + O(S) HTML
Booking list      ≈  O(unique_SKUs × open_K × BOM)  [quadratic in open book]
Stock report      ≈  O(3S)
Factory stock     ≈  O(S + 2L)
AR report         ≈  O(B_open)
Bill/purchase UI  ≈  O(S × BOM) SQL + O(S) DOM on picker
Lookup keystroke  ≈  O(S) DOM create/destroy
```

Nothing here is exponential, but **dashboard, party list, and booking list are superlinear in history** because balances and remainders are recomputed from documents instead of stored or annotated.

---

## Highest-ROI direction (not done in this scan)

1. SQL/annotated **party balances** and **stock balances** (replace P1/P2). Dashboard and lists should `Sum` once, not per row.
2. Rewrite `drawn_qty` to sum **prefetched** caches (or annotate `Sum` in one query per booking set). Makes prefetch actually work.
3. Paginate party, product, purchase, voucher, reports. Kill client-only filter as the sole limiter.
4. Batch stock maps (`GROUP BY product_id`) for dashboard / stock report / low stock instead of `p.on_hand` in a loop.
5. Lookup: cap painted rows (~50), reuse a document fragment, search JSON not `<option>`s; drop duplicate `<select>` fill.
6. Move `base.html` CSS to a hashed static file; `defer` scripts; lazy-load Chart.js / jsQR.
7. Cache `CompanyProfile`; add `CONN_MAX_AGE`; set `STOCKFLOW_DEBUG=0` in production; composite indexes in §45.
8. Collapse `product_state` / `manufacturing_demand` to **one** remaining-qty map per request, not per SKU.

---

## Method / limits

- Static read of `core/` views, models, reports, templates, `lookup.js`, settings. Line numbers from source at scan time.
- Did **not** attach Django Debug Toolbar, `EXPLAIN`, or production query logs. Rankings are complexity-based; actual wall time depends on `P`, `S`, `L`.
- Management commands (`migrate_mdb.py`) and one-off scripts excluded from “webapp feel.”
- Expense module is the only area with real pagination; it is not the global bottleneck.
