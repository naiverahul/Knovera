# Handoff / code map

UI display name **YTNA** (`STOCKFLOW_APP_NAME`). PDFs stamp **YTNA AI**. Product still Orflax Stockflow in repo docs and GST copy.

## What shipped (to 2 Sep 2026)

Built and in-repo:

- Masters: parties (immutable `CUST…` / `SUP…`), GSTIN, transport, bank; products / BOM / customised SKUs; units; categories; rate card + rate sheet.
- Purchases (supplier voucher + raw stock in + price book upsert), receipts/payments (INTAC-style + bill-adjust).
- Production batches: **weighing machine** (open → scale PRINT `POST /api/scale/print/`) or **manual** (open + first `WeighLine` in one POST on `/production/`). Extra manual lines still on batch detail (`batch-manual`). `WeighLine.entry_mode` = `machine` | `manual`.
- Dispatch report + detail + gate two-step QR; bill↔dispatch 1:1; sales voucher fetch-slip / blank-bill; FY bill numbers + bill PDF formats; rate engine.
- Raw-material price book (`RawMaterialPrice`) → weighted avg / BOM unit cost; cost & margin report; low-stock alerts.
- Booking / reserve overlay (`Booking` + available check); booking P&L; sale **and** purchase booking (`Booking.kind`, migration `0032`); bill/purchase lines can point at `booking_line`.
- Negative stock report, reports/charts, company profile, user manager (feature/report/notification grants, `0030`), 2FA + signed-in devices, login lockout, CSP.
- Clay/Intercom chrome, dashboard split panes, in-app + ntfy, backup pipeline, smoke tests, bulk e-invoice JSON.
- **Lookup** search pane (`core/static/core/lookup.js` + `lookup.css`): INTAC-style overlay over a hidden `<select>`. Type name/code, ↑↓ Enter Esc. Used for product / customer / supplier / account / bank pickers (see below). Do **not** add Select2/TomSelect.
- **Mobile search menu** (`core/static/core/mobile/app.js` + `app.css`): bottom sheet + shared search-bar chrome on `/app/`. See [MOBILE_SEARCH.md](MOBILE_SEARCH.md).
- Purchase line rate-calc snapshot (`0031`).
- Stock qty = one number in `Product.unit` (`core/stock.py`). Ledger still stores `delta_units` + `delta_kg`; writers fill the matching column. Uncommitted migration `0033` (3-decimal dispatch/ledger qty) may sit in the working tree with dashboard / product / dispatch / stock-report display updates.

Still open:

- Real RS-232 scale agent at the station (API exists).
- Live GSTZen IRN (`gstzen.py` not present).
- `backup.sh` Token auth for `/api/backup/report/`.
- Warehouse pilot; production polish from live use.

## Lookup — one picker for every master

`Lookup.attach(select, {title, columns, rows, searchHint, placeholder})`. The `<select>` stays in the form and still posts; the overlay is only how you choose.

| Screen | Lookup picks |
| --- | --- |
| Production open | Product |
| Bill | Customer, product, charges A/c, PDF format |
| Purchase | Supplier, PUR A/c, category, product, charges |
| Dispatch | Customer + line product |
| Booking | Party + product |
| Product form | Customised party + BOM raw material |
| Stock ledger | Product filter |
| Stock day book | Party filter |
| Customer / supplier reports | Account (party) filter — same pane as bill/dispatch |
| Receipt / payment | Account (party + PUR A/c) + bank |

Skip enum/`<select>`s (reason, status, UQC, add/less, before/after tax).

## Sales voucher flow (customer-first)

- **New bill** always starts with a choice: **Fetch from Dispatch slip** or **Make new bill** (`bill_new_choice.html`). A bill always has `Bill.dispatch` (blank-bill path creates a stub slip).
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
| Stock qty (unit-canonical) | `core/stock.py` |
| Forms | `core/forms.py` |
| Web UI | `core/views.py` + `core/templates/core/` |
| Master picker (search pane) | `core/static/core/lookup.js` + `lookup.css` |
| Mobile search menu | `core/static/core/mobile/app.js` (`openSearchMenu`) + `app.css` |
| Auth / 2FA / devices | `core/views_auth.py`, `core/totp.py`, `core/two_factor_policy.py` |
| Grants | `core/access.py` + `core/middleware.py` |
| API (scale / gate / bill / backup / booking) | `core/api.py` |
| Costing / booking quote | `core/costing.py` |
| Rate engine | `core/rate_engine.py` |
| E-invoice payload | `core/einvoice/payload.py` (GSTZen client not wired) |
| URLs | `stockflow/urls.py` |
| Push | `core/notify.py` |
| Tokens / chrome | `core/templates/core/base.html` — [DESIGN.md](DESIGN.md) |
| Backup / DR | `scripts/backup.sh`, `restore_dump.sh`, `db_check.py` + systemd/cron — see [deploy.md](deploy.md) |
| Smoke test | `scripts/smoke_test.py` |
| 2FA merge guard | `scripts/check_2fa_merge.sh` + `dev/README.md` |

**Production templates:** `batch_list.html` (open: machine vs manual + product Lookup), `batch_detail.html` (lines + extra manual form). URLs: `batch-list`, `batch-open`, `batch-manual`, `batch-close`, `batch-lines-json`.

**Dispatch templates:** `report_dispatch.html` (grid), `dispatch_detail.html` (lines), `dispatch_form.html` (entry/edit), `dispatch_cancel_confirm.html`, `gate_scan.html`, `print_docs.html` (slip only).

**Booking templates:** `booking_list.html`, `booking_form.html`, `booking_detail.html`, `booking_cancel_confirm.html`, `report_booking_pnl.html`.

Migrations through **`0032`** (`0022`–`0025` dispatch/billing link, `0026` in-app `AppNotification`, `0027` `RawMaterialPrice`, `0028` `Booking` / `BookingLine`, `0029` two-factor + devices, `0030` user access grants, `0031` purchase line rate-calc, `0032` booking kind + bill/purchase ↔ booking_line). Uncommitted: **`0033`** stock qty 3-decimal. Interim filing: **Utility → Bulk e-invoice JSON** downloads NIC INV-01 ZIP for portal bulk upload; live GSTZen IRN comes later (`EINVOICE_PLAN.md`).

## Notifications (in-app + ntfy)

- Titlebar **bell** (dropdown) → `/notifications/` feed (filter by type / unread).
- Events: production weigh line (`entry`), published slip + gate confirm + unbilled reminder (`dispatch`), backup run (`backup`), low stock (`stock` when on-hand &lt; `CompanyProfile.low_stock_threshold`).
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

- Stand-alone from challan/bill. `Booking` + `BookingLine`. Slip no `BK{yymm}{seq}`. `kind` = sale (customer) or purchase (supplier).
- **Reserve** is an overlay: `available = on_hand − reserved`. No `StockLedger` row. Dispatch still allows negative; booking **refuses** qty above available (409 + shortfalls).
- **Save & reserve** via `/booking/new/` (JS → `POST /api/booking/`). Default rate = `unit_cost` (BOM / purchase avg), else rate-engine, else `sale_rate`. Override stored on the line.
- **Create dispatch** copies lines to a normal slip; hold stays until **gate**, then booking → Fulfilled and overlay drops (physical stock-out once).
- Cancel reserved booking releases the hold. Linked un-gated slip is unlinked.
- P&amp;L: **Reports → Booking Profit / Loss** and `manage.py booking_profit_loss` (cron sample: `scripts/cron/booking_profit_loss.cron`). Compares booked rate vs billed sold rate.
- UI: Dashboard **Book order**, toolbar **BK**, Transactions → Bookings, product list button.

## APIs

Session auth + CSRF. No HTTP Basic.

- `POST /api/scale/print/` — scale agent PRINT into open batch
- `GET/POST /api/gate/lookup/` — fetch slip by QR or slip no (no stock change)
- `POST /api/gate/scan/` — mark dispatched / stock out once
- `POST /api/dispatch/<id>/bill/` — slip → bill (DRF)
- `POST /api/backup/report/` — backup.sh → app + ntfy (needs session; Token header currently unused — see STRIX)
- `GET/POST /utility/einvoice-json/` — bulk NIC JSON ZIP for IRP upload (no live IRN yet)
- `GET /api/raw-material-price/<product_code>/history/` — price timeline + averages
- `POST /rate/eval/` — rate engine: resolve inputs + run formulas (category / draft / product+overrides)
- `GET /api/booking/default-rate/?product_id=` — on-hand, reserved, available, unit cost, rate-engine, default rate
- `POST /api/booking/` — create + reserve (409 + `shortfalls` if not enough stock)
- `GET/POST /api/booking/<id>/reserve/` — retrieve / idempotent reserve
- `GET /bills/party-rates/<party_id>/` — latest billed rate per product for one customer (voucher rate defaults)

## Reports (stock / dispatch)

- **Dispatch Report** — filters including billing status (unbilled / billed); slip links to detail; one-click create bill.
- **Negative Stock** — products with ledger balance &lt; 0 (over-dispatch allowed).
- **Cost &amp; Margin** — sale rate vs weighted avg / BOM unit cost.
- **Stock Report** — on-hand with negative row highlight; machine vs manual production split.
- **Pending Gate Slips** — published slips not yet gated.
- **Booking Profit / Loss** — booked rate vs billed sold rate.
- **Stock ledger** — every movement; product filter is Lookup.

There is no separate "pending challan book" report — unbilled gated slips are the Dispatch Report **unbilled** filter plus **New bill → Fetch from Dispatch slip**.

## Env / run

`STOCKFLOW_DB_*` on the factory box → **127.0.0.1** (local Postgres). Aurora credentials are for `backup.sh` / restore only — GitHub CI never writes them. `STOCKFLOW_NTFY_*`. Dev laptop: venv → migrate → createsuperuser → `runserver`. Merge `dev` → `main` via PR so CI runs; then pull `main` on ECS and `migrate` there. User grants: Company → User Manager. Full steps: [deploy.md](deploy.md).

## Hardware intent

RS-232 heavy-duty scale (~150 kg) + A4 printer + mini PC + UPS; gate phone for QR. **No** label printers / per-unit barcodes. See BUY.md.
