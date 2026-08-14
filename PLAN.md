# Orflax Stockflow — System Plan

One monolith. One PostgreSQL. A local Linux box in the factory runs everything; AWS is for push notifications, offsite backup, and remote access. No microservices.

## Open-source decision

Searched packaged options first:

- **Odoo Community** — the only major open-source ERP that is exactly a Python + PostgreSQL monolith with billing, BOM auto-deduction, and sales charts built in. Rejected as the base because every Orflax flow (10-unit PRINT entry, remainder prompt, gate-QR dispatch, slip-vs-bill split, pen-drive backup checks) would be custom Odoo module development — a heavier skill than building the flows directly.
- **ERPNext** — runs on MariaDB, conflicts with the one-Postgres rule.
- **Chosen: custom monolith on an open-source stack** — Django + Django REST Framework + PostgreSQL, Chart.js for graphs, `qrcode` for slip QR, **ntfy (self-hosted, open source)** for mobile push. Everything is open source; nothing is licensed.

## Architecture

```
Factory Linux box (monolith)
├── PostgreSQL  (the only database)
├── Django app  (web UI + REST API for mobile)
├── Scale agent (RS-232 PRINT → localhost API)
└── backup.sh   (systemd timer → pen drive + S3 + ntfy)

AWS (small EC2 or Lightsail)
├── ntfy server (push to Android/iOS app on each entry / dispatch / backup event)
└── S3 bucket   (offsite encrypted dumps)

Phones: gate QR scan (web/app) + ntfy app for notifications
```

## Modules (all in this repo)

1. **Masters** — products (finished + raw material), customers/parties, transports, users.
2. **Composition (BOM)** — each finished product lists raw materials per unit. When production entry is logged, raw material stock **auto-decreases** by composition × units; finished stock increases.
3. **Entry (production)** — batch open → product → PRINT logs weight + unit count (default 10) → close → remainder prompt → manual/machine tagged rows. Same as SPEC.md.
4. **Dispatch** — party, lines, transport, vehicle number (mandatory, Indian format check). A4 slip with QR. Gate scan reduces stock. Slip ≠ bill.
5. **Billing** — standard invoice: bill number series, date, party with GSTIN field, line items (qty, rate, amount), tax %, totals in words. Three prints: dispatch slip / bill / both. Any dispatch slip converts to a bill in one click; open slips are listed for easy conversion.
6. **Reports & graphs** — sales by day/month/party/product (Chart.js), stock on hand, **production loss**: raw material consumed (by composition) vs finished goods weight actually produced, per batch and per period, shown as yield % and loss kg.
7. **Notifications** — ntfy topic per event type: `entry` (each PRINT/batch close), `dispatch` (each gate scan), `backup` (success/failure/reminder). Phones subscribe via the ntfy app.
8. **Backups** — see below. Backup health is a first-class screen in the web app.

## Backup design (thorough, verified)

Nightly `backup.sh` via systemd timer:

1. `pg_dump -Fc` to `/var/backups/stockflow/` (compressed, custom format).
2. **Verify 1 — integrity:** `pg_restore --list` on the dump (readable archive).
3. **Verify 2 — real restore test:** restore into a scratch database `stockflow_verify`, count rows in key tables, compare with live counts, then drop it. A dump that cannot restore is treated as FAILURE.
4. **SHA-256 checksum** stored beside the dump.
5. **Pen drive:** if a drive labelled `STOCKBAK` is mounted, copy dump + checksum, re-read from the drive, re-hash, compare. If no drive is mounted → ntfy **reminder** "insert backup pen drive".
6. **S3 offsite:** encrypted upload (`aws s3 cp` with SSE) — survives fire/theft of the local box.
7. **ntfy notification** every run: success (with size + duration), failure (with step that failed), or reminder. Silence is never assumed to be success — the web app shows "last verified backup" age and turns red after 36 h.
8. Retention: 14 daily local, 8 weekly on S3; pen drive keeps whatever fits, oldest deleted first.

## Stack

| Piece | Choice |
| --- | --- |
| Language / framework | Python 3.12, Django 5 (monolith) |
| API for mobile | Django REST Framework |
| Database | PostgreSQL 16 (only database) |
| Graphs | Chart.js on Django templates |
| QR / print | `qrcode` lib, A4 print via browser CSS |
| Push | ntfy (self-hosted on AWS) |
| Scale agent | Python + `pyserial`, posts to localhost API |
| Backup | bash + `pg_dump` + systemd timer + S3 |

## Milestones

1. Scaffold + masters + stock ledger (this week)
2. Entry flow with simulator (fake PRINT), then real RS-232
3. Dispatch + slip QR + gate scan page
4. Billing + slip→bill conversion + A4 prints
5. Graphs + loss report
6. ntfy events + backup system + backup health screen
7. Warehouse pilot
