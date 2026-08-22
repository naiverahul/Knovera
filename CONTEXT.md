# Orflax Stockflow — Context Summary

Short handoff doc for humans and agents. Detail lives in [SPEC.md](SPEC.md), [FEATURES.md](FEATURES.md), [PLAN.md](PLAN.md), [BUY.md](BUY.md), [README.md](README.md).

## What it is

Custom Django monolith replacing **INTAC Accounting** for Orflax (India) Pvt. Ltd.: masters, vouchers, GST billing, purchases, party ledgers, factory production weigh-in, dispatch slips with gate-QR, stock, reports, local Postgres + Aurora backup dumps + ntfy push. **Live DB = Postgres on the ECS/EC2 100 GB disk.** Aurora RDS is **backup/DR only** (hourly dump day, 2-hourly 01:00–07:00). Bill PDFs not stored (regenerate from Bill + BillFormat). No microservices. Not Odoo/ERPNext (rejected — flows too custom). Deploy / merge: [deploy.md](deploy.md).

## Architecture (locked)

```
Factory Linux / ECS (100 GB): Django → local Postgres :5432  (live)
                 backup.sh  → dump local → Aurora RDS (DR copy)
Scale agent + gate API on the same app.
AWS: Aurora (private) + ntfy + optional S3 dumps
Phones: gate QR scan page + ntfy app
```

Stack: Python 3.12, Django 5, DRF, PostgreSQL 16, Chart.js, `qrcode`, `pyserial`, ntfy, systemd + `pg_dump`.

## Core workflows

1. **Production entry** — open batch → product → scale PRINT (default 10 units) → close → remainder prompt → stock + BOM raw deduct. Tags: `machine` / `manual` (>100 kg or small lots).
2. **Dispatch + billing** — see **Dispatch & billing (linked)** below.
3. **Accounting** — customers/suppliers, receipts/payments, purchases, GST bills (CGST+SGST vs IGST by state), party ledgers. No full journal / trial balance / balance sheet yet.
4. **Sales voucher** — same INTAC shell as purchase (toolbar, entry strip, other charges, details overlay). Lines support a rate build-up (`1.814 * 410 = 743.74` rows summing into the rate) that prints under the item.

## Dispatch & billing (linked)

### Dispatch slip (challan)

- Entry: party + dynamic product lines (qty in product’s stock unit; optional weight kg). No rate on slip — rates on the sales bill.
- Slip no: `DS{yymm}{seq}` e.g. `DS26080001`. Immutable. One **QR** on A4 print (no barcode; no per-unit labels).
- **Publish:** `Draft` / `Published` / `Cancelled` (`Dispatch.status`).
- **Billing:** `Billed` / `Unbilled` — derived from linked `Bill` (not a status field on dispatch).
- Billed slips are always **Published**.
- **Dispatch report** (`/reports/dispatch/`, also **Transactions → Challan / Dispatch**) — single list with date/publish/billing filters. No line detail in grid; click slip → **detail** (`/dispatch/<pk>/`) for full lines + gate + bill link (works for cancelled too).
- Edit slip from report/detail when not cancelled. Cancel only when **Unbilled**; if billed, confirm popup must **delete the linked bill** first (`dispatch_cancel` + `bill_delete`). Cancel reverses gate stock if already dispatched.

### Gate

- `/gate/` — scan QR (or type slip no fallback) → **fetch** slip (`POST /api/gate/lookup/`) → review lines → **Mark material dispatched** (`POST /api/gate/scan/`) → stock out once (idempotent).
- `gate_confirm_method`: `QR code`, `Typed slip number`, or `Auto from bill`.
- Stock reduction allows **negative** balances; see **Reports → Negative Stock**.

### Bill ↔ dispatch (1:1)

- **Every `Bill` has exactly one `Dispatch`** (`Bill.dispatch` required, `PROTECT`). A dispatch may exist **without** a bill (unbilled challan).
- **Path A — Bill from slip:** unbilled slip → **create bill** / `Bill.from_dispatch()` → lines copied (product, qty, unit, rate from slip or `sale_rate`).
- **Path B — Bill without prior challan:** **Sales → New bill** → choose **Make new bill** → blank voucher; on save stub slip is filled from bill lines and **marked dispatched** (`ensure_dispatch_slip`, `gate_confirm_method = bill`).
- **Path C — Fetch from dispatch:** **Sales → New bill** → **Fetch from Dispatch slip** → pick unbilled slip → bill voucher with slip lines.
- Deleting a bill leaves the slip on file as **Unbilled** (Published if gated, else Draft). Slip is not deleted with the bill.

## UI conventions (current)

- **Bright light theme**, teal `#0d9488` accent, keyboard-first (`F2` new, `/` search, `Ctrl+P` print).
- **Chrome:** titlebar (brand → dashboard) + **horizontal menubar** with dropdowns (Company / Masters / Vouchers / Transactions / Reports / Utility) + **INTAC-style icon toolbar** — not a left sidebar (FEATURES.md sidebar note is outdated).
- **Dashboard:** two independently scrollable panes — left = cards/actions/charts; right = pinned “Recent stock activity”.
- **Party (Customer/Supplier) form:** INTAC toolbar New / Edit / Delete / Save / Print / View / Exit. List opens **view-only**; edit/print from toolbar. Same flow for customers and suppliers.
- **User Manager** under Company (custom UI). `/admin/` redirects there — do not rely on Django admin for day-to-day.

## Bill numbers (locked)

- Printed number `bill_no` = financial-year series `26-27/000001` (`Bill.next_bill_no`, FY from bill date, serial restarts each year). **Editable** on the voucher; uniqueness enforced.
- Database key is `bill_uid` = `SB00000001` (`Bill.next_uid`) — minted once, silently restored on every save, never editable.
- FY start month, serial width and first serial of a new FY live in `CompanyProfile` (Company Information) so an INTAC run can be continued.

## Bill PDF formats (entity, not one global template)

- `BillFormat` = a named A4 layout: `header_height_mm`, `footer_height_mm`, `page_margin_mm` and `elements` (JSON list of boxes placed in mm). One row is `is_default`; `Bill.bill_format` picks a format per bill and falls back to the default (`Bill.print_format`).
- Two box types only: `text` (font / size / bold / italic / underline / align / colour / line-height, tokens like `{{company_name}}`, `{{page}}`) and `image` (uploaded photo with `zoom` + `ox`/`oy` = crop-pan inside the box). Uploads go to `MEDIA_ROOT/bill_format/` via `BillFormatAsset`.
- Rendering lives in `core/static/core/billsheet.js` + `billsheet.css`: it paints A4 sheets, repeats the bands on every page and pushes overflowing item rows onto new sheets. Body markup is the fixed partial `core/templates/core/_bill_body.html` — used by both the print page and the designer, so preview == print.
- Designer `/settings/pdf-formats/<pk>/design/` (Owner) is the preview page itself: drag/resize boxes, drag band edges for height, double-click text to type. No third-party editor library — `core/static/core/billdesign.js`.
- Text is written with `textContent` and images must be same-site paths; `_clean_elements` in `views.py` clamps every number and whitelists fonts/colours/alignments on save.

## Rate engine (named formulas, no Excel)

- `ProductCategory` owns `RateVariable` rows (inputs; scope = constant / global rate-card / per-product / per-line) and `RateFormula` rows (expressions over those names, e.g. `net_weight = gross_weight - reels_sr*0.150`). One formula per category is `is_rate` → becomes the bill-line rate.
- Evaluation: `core/rate_engine.py` — simpleeval (safe AST), `^` = power, postfix `x%` = x/100 (Excel-style), IF/ROUND/MIN/MAX/ABS/FLOOR/CEIL/SQRT, topo-sorted, cycle/unknown-name validation. Floats internally (matches the Excel sheets it replaces), rate quantized to 2dp. Designer auto-generates codes from names (locked once saved); units are a dropdown (kg / ₹ / nos / %).
- Global rates live in `RateCardEntry` (Masters → Rate Card): update copper/PVC rate once, every product follows.
- Designer `/categories/<pk>/sheet/` (Owner): Excel-feel grid + live test column via `POST /rate/eval/` (accepts saved category, or draft definition, or product + overrides).
- Product master: `Product.category` + `ProductRateValue` (Rates tab, live preview). Bill voucher: picking a categorised product opens a breakdown panel — every input editable per line, per-row Print checkbox; saved as `BillLine.rate_calc` snapshot (server recomputes on save; old bills immune to later rate/formula changes). Printable rows render under the item next to the legacy `components` build-up, which still works for plain products.
- Seed: `manage.py seed_rate_categories` (EVO copper/alu, PVC compound, charak job).

## Sales voucher flow (customer-first)

- **New bill** always starts with a choice: **Fetch from Dispatch slip** or **Make new bill** (`bill_new_choice.html`).
- Product picking is disabled until a customer is chosen; the picker then shows standard products + that customer's customised (`Product.party`) ones only. Lines grid shows a GST% column; ✎ on a line loads it back into the entry strip (Add becomes Update, same row + db id, rate-engine snapshot restored with the bill's own values).
- Rate defaults on product pick: last rate billed to that customer (`GET /bills/party-rates/<party_id>/`, Postgres `DISTINCT ON`, optional `?exclude_bill=`) > `Product.sale_rate`; a hint line shows "Last billed … on <bill_no>". The picker has a "Last billed" column. For rate-engine products the panel also seeds the last bill's typed inputs + print ticks (line/product scope only — globals always follow today's Rate Card). Saving a bill writes billed product-scope inputs back to `ProductRateValue` — the latest bill becomes the product's new default (line scope stays per-line, globals never write back). Printed sheet (`_bill_body.html`) has a GST% column.
- Indexes for scale (migration `0021`): `Bill(party, -bill_date, -id)`, `Bill(-bill_date, -id)`, `BillLine(product, -id)`.

## Party codes (locked)

- Unique key is **`Party.code`**, not name.
- Auto-generated, immutable after create: `CUST000001…` customers, `SUP000001…` suppliers (prefix + 6 digits, always incremental via `Party.next_code` / `ensure_code`).
- Delete blocked if non-zero ledger balance or draft ungated dispatch slips (`Party.delete_blockers`).

## Access

Company → User Manager. No Owner / Office / Gate dropdown.

Tick **features** (screens), **reports**, and **notifications** per user. Search filters the list. Superusers (`createsuperuser`) keep full access and mandatory 2FA. Existing Office / Gate groups are copied into grants by migration `0030`.

## Key code map

| Area | Where |
| --- | --- |
| Models / business rules | `core/models.py` |
| Forms | `core/forms.py` |
| Web UI | `core/views.py` + `core/templates/core/` |
| API (scale / gate / bill / backup / booking) | `core/api.py` |
| Costing / booking quote | `core/costing.py` |
| URLs | `stockflow/urls.py` |
| Push | `core/notify.py` |
| Backup / DR | `scripts/backup.sh` (local → Aurora), `restore_dump.sh`, `db_check.py` + systemd/cron — see [deploy.md](deploy.md) |
| Smoke test | `scripts/smoke_test.py` |

**Dispatch templates:** `report_dispatch.html` (grid), `dispatch_detail.html` (lines), `dispatch_form.html` (entry/edit), `dispatch_cancel_confirm.html`, `gate_scan.html`, `print_docs.html` (slip only).

**Booking templates:** `booking_list.html`, `booking_form.html`, `booking_detail.html`, `booking_cancel_confirm.html`, `report_booking_pnl.html`.

Migrations through **`0028`** (`0022`–`0025` dispatch/billing link, `0026` in-app `AppNotification`, `0027` `RawMaterialPrice`, `0028` `Booking` / `BookingLine`). Interim filing: **Utility → Bulk e-invoice JSON** downloads NIC INV-01 ZIP for portal bulk upload; live GSTZen IRN comes later (`EINVOICE_PLAN.md`).

## Notifications (in-app + ntfy)

- Titlebar **bell** (dropdown) → `/notifications/` feed (filter by type / unread).
- Events: production weigh line (`entry`), first gate on slip (`dispatch`), backup run (`backup`), low stock (`stock` when on-hand &lt; `CompanyProfile.low_stock_threshold`).
- Stored as `AppNotification`; also pushed to ntfy when `STOCKFLOW_NTFY_URL` set.
- Unread badge on bell via context processor.

## Raw-material price book & margin

- `RawMaterialPrice` — product, `effective_from`, **qty**, rate, source (`purchase` / `market` / `opening`), optional `purchase_line` (1:1).
- Saving a `PurchaseLine` upserts its price row (voucher is source of truth for that buy). Market/opening rows are append-only via product **Prices** screen.
- `core/costing.py`: `average_raw_cost` = Σ(rate×qty)/Σ(qty); `bom_unit_cost` rolls BOM; `unit_cost` = BOM if present else own average.
- Sales voucher shows **unit cost / margin hint** (warns on loss; does **not** block save).
- Report: **Reports → Cost & Margin** (`/reports/cost-margin/`). Product: `/products/<pk>/prices/`. API: `GET /api/raw-material-price/<code>/history/`. Command: `manage.py calc_average_cost`.
- Dashboard card lists BOM raw averages + low-stock list when threshold &gt; 0.

## Booking (order hold — not dispatch)

- Stand-alone from challan/bill. `Booking` + `BookingLine`. Slip no `BK{yymm}{seq}`.
- **Reserve** is an overlay: `available = on_hand − reserved`. No `StockLedger` row. Dispatch still allows negative; booking **refuses** qty above available (409 + shortfalls).
- **Save & reserve** via `/booking/new/` (JS → `POST /api/booking/`). Default rate = `unit_cost` (BOM / purchase avg), else rate-engine, else `sale_rate`. Override stored on the line.
- **Create dispatch** copies lines to a normal slip; hold stays until **gate**, then booking → Fulfilled and overlay drops (physical stock-out once).
- Cancel reserved booking releases the hold. Linked un-gated slip is unlinked.
- P&amp;L: **Reports → Booking Profit / Loss** and `manage.py booking_profit_loss` (cron sample: `scripts/cron/booking_profit_loss.cron`). Compares booked rate vs billed sold rate.
- UI: Dashboard **Book order**, toolbar **BK**, Transactions → Bookings, product list button.

## APIs

- `POST /api/scale/print/` — scale agent PRINT into open batch
- `GET/POST /api/gate/lookup/` — fetch slip by QR or slip no (no stock change)
- `POST /api/gate/scan/` — mark dispatched / stock out once
- `POST /api/dispatch/<id>/bill/` — slip → bill (DRF)
- `POST /api/backup/report/` — backup.sh → app + ntfy
- `GET/POST /utility/einvoice-json/` — bulk NIC JSON ZIP for IRP upload (no live IRN yet)
- `GET /api/raw-material-price/<product_code>/history/` — price timeline + averages
- `POST /rate/eval/` — rate engine: resolve inputs + run formulas (category / draft / product+overrides)
- `GET /api/booking/default-rate/?product_id=` — on-hand, reserved, available, unit cost, rate-engine, default rate
- `POST /api/booking/` — create + reserve (409 + `shortfalls` if not enough stock)
- `GET/POST /api/booking/<id>/reserve/` — retrieve / idempotent reserve
- `GET /bills/party-rates/<party_id>/` — latest billed rate per product for one customer (voucher rate defaults)

## Reports (stock / dispatch)

- **Dispatch Report** — filters + billing/publish columns; slip links to detail.
- **Negative Stock** — products with ledger balance &lt; 0 (over-dispatch allowed).
- **Cost &amp; Margin** — sale rate vs weighted avg / BOM unit cost.
- **Stock Report** — on-hand with negative row highlight.
- **Pending Gate Slips** — draft slips not yet gated.
- **Booking Profit / Loss** — booked rate vs billed sold rate.

## Env / run

`STOCKFLOW_DB_*` on the factory box → **127.0.0.1** (local Postgres). Aurora credentials are for `backup.sh` / restore only — GitHub CI never writes them. `STOCKFLOW_NTFY_*`. Dev laptop: venv → migrate → createsuperuser → `runserver`. Merge `dev` → `main` via PR so CI runs; then pull `main` on ECS and `migrate` there. User grants: Company → User Manager. Full steps: [deploy.md](deploy.md).

## Hardware intent

RS-232 heavy-duty scale (~150 kg) + A4 printer + mini PC + UPS; gate phone for QR. **No** label printers / per-unit barcodes. See BUY.md.

## Status snapshot (Aug 2026)

Built and in-repo: masters (parties with INTAC fields + immutable codes), products/BOM, purchases, vouchers, production batches, **dispatch report + detail + gate two-step QR**, **bill↔dispatch 1:1**, sales voucher with fetch-slip / blank-bill paths, FY bill numbers + bill PDF formats, rate engine, **raw-material price book** (`RawMaterialPrice` from purchases → weighted avg / BOM unit cost), cost & margin report, low-stock alerts (`CompanyProfile.low_stock_threshold`), **booking / reserve overlay** (`Booking` + available stock check), booking P&amp;L, negative stock report, reports/charts, company profile, user manager, horizontal menu UI, dashboard split panes, backup pipeline + ntfy hooks, smoke tests.

Still typical next work: real RS-232 scale agent at the station, warehouse pilot, INTAC `.mdb` master/opening import, production polish from live use.
