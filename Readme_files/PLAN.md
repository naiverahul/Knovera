# Orflax Stockflow — System Plan

One monolith. One live PostgreSQL on the factory ECS/EC2 box. Aurora is backup/DR only. AWS also hosts ntfy and optional S3 dumps. No microservices.

UI display name: **YTNA** (`STOCKFLOW_APP_NAME`). PDFs keep **YTNA AI**. Repo / legal / GST flows still say Orflax Stockflow.

## Open-source decision

Searched packaged options first:

- **Odoo Community** — the only major open-source ERP that is exactly a Python + PostgreSQL monolith with billing, BOM auto-deduction, and sales charts built in. Rejected as the base because every Orflax flow (10-unit PRINT entry, remainder prompt, gate-QR dispatch, slip-vs-bill split, pen-drive backup checks) would be custom Odoo module development — a heavier skill than building the flows directly.
- **ERPNext** — runs on MariaDB, conflicts with the one-Postgres rule.
- **Chosen: custom monolith on an open-source stack** — Django + Django REST Framework + PostgreSQL, Chart.js for graphs, `qrcode` for slip QR, **ntfy (self-hosted, open source)** for mobile push. Everything is open source; nothing is licensed.

## Architecture

```
ECS/EC2 factory instance (~100 GB)
├── PostgreSQL 16     live writer (STOCKFLOW_DB_HOST=127.0.0.1)
├── Django 6.1        web UI + REST API (session auth)
├── Scale agent       RS-232 PRINT → localhost API  (API exists; agent not in-repo yet)
└── backup.sh         systemd timer → local dump + Aurora + optional pen/S3 + ntfy

AWS
├── ntfy server        push to phones (entry / dispatch / backup / stock)
├── Aurora Serverless  DR copy only — app does not write here by day
└── S3 bucket          optional offsite encrypted dumps

Phones: /gate/ in the browser for QR + ntfy app for notifications
```

Locked deploy rules: [deploy.md](deploy.md). Live DB is **local Postgres**. Do not point Django at the Aurora cluster endpoint for daily work.

## Modules (all in this repo)

1. **Masters** — products (finished + raw material), parties (immutable `CUST…` / `SUP…` codes), transports, banks, units, users / grants.
2. **Composition (BOM)** — each finished product lists raw materials per unit. When production entry is logged, raw material stock **auto-decreases** by composition × units; finished stock increases.
3. **Entry (production)** — batch open → product → PRINT logs weight + unit count (default 10) → close → remainder prompt → manual/machine tagged rows. Same as SPEC.md.
4. **Dispatch** — party, lines, transport, vehicle number (mandatory, Indian format check). A4 slip with QR. Gate scan reduces stock. Slip ≠ bill. Bill requires a slip (`Bill.dispatch`).
5. **Billing** — FY series `26-27/000001` + immutable `bill_uid`, GSTIN, rate engine, CGST/SGST vs IGST, round-off, amount in words, A4 `BillFormat` designer. Fetch-from-slip or blank bill (stub slip). Bulk e-invoice JSON for IRP; live GSTZen IRN later.
6. **Booking** — order hold overlay (`BKyymm####`); available = on-hand − reserved; convert to dispatch; P&L vs billed rate.
7. **Reports & graphs** — sales, stock, negative stock, stock ledger, cost & margin, production loss, booking P&L, dispatch, pending gate slips, GST summary, backup health.
8. **Notifications** — in-app bell (`AppNotification`) + ntfy topics `entry` / `dispatch` / `backup` / `stock`.
9. **Access / security** — per-user grants (User Manager), Owner 2FA, signed-in devices, login lockout, CSP, session-only DRF auth.
10. **Backups** — verified dumps; backup health is a first-class screen.

## Backup design (thorough, verified)

Hourly `backup.sh` via systemd timer (night 01–07 → hours 01/03/05/07 only):

1. `pg_dump -Fc` to `/var/backups/stockflow/` (compressed, custom format) from **local** Postgres.
2. **Verify 1 — integrity:** `pg_restore --list` on the dump (readable archive).
3. **Verify 2 — real restore test:** restore into a scratch database, count rows in key tables, compare with live counts, then drop it. Default once daily at 03:00.
4. **SHA-256 checksum** stored beside the dump.
5. **Pen drive:** if a drive labelled `STOCKBAK` is mounted, copy dump + checksum, re-read, re-hash, compare. If no drive → ntfy **reminder**.
6. **S3 offsite:** encrypted upload (`aws s3 cp` with SSE) — survives fire/theft of the local box.
7. **Aurora:** restore or dump-copy onto the Writer so instance death has a rebuild source.
8. **ntfy + in-app** every run. Silence is never assumed success — the web app shows "last verified backup" age and turns red after 36 h.
9. Retention: 14 daily local; pen drive keeps whatever fits, oldest deleted first.

## Stack

| Piece | Choice |
| --- | --- |
| Language / framework | Python 3.12, Django 6.1 (monolith) |
| API | Django REST Framework, `SessionAuthentication` only |
| Database | PostgreSQL 16 — live on instance; Aurora = DR |
| Graphs | Chart.js on Django templates |
| QR / print | `qrcode` + Pillow, A4 print via browser CSS |
| Push | ntfy (self-hosted on AWS) + in-app bell |
| Rate formulas | `simpleeval` 1.0.5 |
| Scale agent | Python + `pyserial` (planned) posts to localhost API |
| Backup | bash + `pg_dump` + systemd timer + Aurora / S3 |
| UI | Clay terracotta + Intercom cream — [DESIGN.md](DESIGN.md) |

## Milestones

| # | Scope | Status |
| --- | --- | --- |
| 1 | Scaffold + masters + stock ledger | Done |
| 2 | Entry flow (simulator / API); real RS-232 agent | API done; agent not in-repo |
| 3 | Dispatch + slip QR + gate two-step scan | Done |
| 4 | Billing + slip→bill + A4 formats | Done |
| 5 | Graphs + loss / cost / booking P&L | Done |
| 6 | ntfy + in-app + backup system + backup health | Done |
| 7 | Warehouse pilot | Open |
| — | Live GSTZen IRN (bulk JSON already ships) | Open — [EINVOICE_PLAN.md](EINVOICE_PLAN.md) |
