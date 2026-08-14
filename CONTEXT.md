# Orflax Stockflow — Context Summary

Short handoff doc for humans and agents. Detail lives in [SPEC.md](SPEC.md), [FEATURES.md](FEATURES.md), [PLAN.md](PLAN.md), [BUY.md](BUY.md), [README.md](README.md).

## What it is

Custom Django monolith replacing **INTAC Accounting** for Orflax (India) Pvt. Ltd.: masters, vouchers, GST billing, purchases, party ledgers, factory production weigh-in, dispatch slips with gate-QR, stock, reports, verified backups, ntfy push. One PostgreSQL. No microservices. Not Odoo/ERPNext (rejected — flows too custom).

## Architecture (locked)

```
Factory Linux box: PostgreSQL + Django (web + DRF API) + scale agent + backup.sh
AWS: ntfy server + S3 encrypted dumps
Phones: gate QR scan page + ntfy app
```

Stack: Python 3.12, Django 5, DRF, PostgreSQL 16, Chart.js, `qrcode`, `pyserial`, ntfy, systemd + `pg_dump`.

## Core workflows

1. **Production entry** — open batch → product → scale PRINT (default 10 units) → close → remainder prompt → stock + BOM raw deduct. Tags: `machine` / `manual` (>100 kg or small lots).
2. **Dispatch** — party + lines + transport + vehicle (Indian format) → A4 slip with **one QR** (not per-unit barcodes) → gate scan reduces stock (idempotent). Slip ≠ bill; convert slip → bill in app. Prints: slip / bill / both.
3. **Accounting** — customers/suppliers, receipts/payments, purchases, GST bills (CGST+SGST vs IGST by state), party ledgers. No full journal / trial balance / balance sheet yet.
4. **Sales voucher** — same INTAC shell as purchase (toolbar, entry strip, other charges, details overlay). Lines support a rate build-up (`1.814 * 410 = 743.74` rows summing into the rate) that prints under the item.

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

## Party codes (locked)

- Unique key is **`Party.code`**, not name.
- Auto-generated, immutable after create: `CUST000001…` customers, `SUP000001…` suppliers (prefix + 6 digits, always incremental via `Party.next_code` / `ensure_code`).
- Delete blocked if non-zero ledger balance or pending dispatches (`Party.delete_blockers`).

## Roles

| Group | Access |
| --- | --- |
| Owner | Everything (superusers treated as Owner) |
| Office | Entry, billing, masters |
| Gate | Gate scan only |

Bootstrap: `manage.py bootstrap_roles`.

## Key code map

| Area | Where |
| --- | --- |
| Models / business rules | `core/models.py` |
| Forms | `core/forms.py` |
| Web UI | `core/views.py` + `core/templates/core/` |
| API (scale / gate / bill / backup) | `core/api.py` |
| URLs | `stockflow/urls.py` |
| Push | `core/notify.py` |
| Backup script | `scripts/backup.sh` + systemd units |
| Smoke test | `scripts/smoke_test.py` |

Migrations through `0016_billformat_billformatasset_and_more`.

## APIs

- `POST /api/scale/print/` — scale agent PRINT into open batch
- `POST /api/gate/scan/` — slip QR → stock out once
- `POST /api/dispatch/<id>/bill/` — slip → bill
- `POST /api/backup/report/` — backup.sh → app + ntfy

## Env / run

`STOCKFLOW_DB_*`, `STOCKFLOW_NTFY_URL`, `STOCKFLOW_NTFY_TOPIC_PREFIX`, `STOCKFLOW_NTFY_TOKEN`. Dev: venv → migrate → createsuperuser → `bootstrap_roles` → `runserver`. DB user/db: `stockflow`.

## Hardware intent

RS-232 heavy-duty scale (~150 kg) + A4 printer + mini PC + UPS; gate phone for QR. **No** label printers / per-unit barcodes. See BUY.md.

## Status snapshot (Aug 2026)

Built and in-repo: masters (parties with INTAC fields + immutable codes), products/BOM, purchases, vouchers, production batches, dispatch + gate QR, sales vouchers with FY bill numbers + bill PDF formats, reports/charts, company profile, user manager, horizontal menu UI, dashboard split panes, backup pipeline + ntfy hooks, smoke tests.

Still typical next work: real RS-232 scale agent at the station, warehouse pilot, INTAC `.mdb` master/opening import, harden roles on every view, production polish from live use.
