# Orflax Stockflow (UI name: YTNA)

Accounting + factory system: masters, receipts/payments, purchases, GST billing, dispatch slips with gate-QR, production weigh-in, booking/reserve, stock, reports with graphs. One Django monolith. Live data = Postgres on the factory ECS/EC2 box. Aurora is backup/DR only. Push via self-hosted ntfy. Verified dumps to instance volume (+ optional pen drive / S3). Bill PDFs are not stored — Print regenerates from bill + format rows.

- Chrome brand: **YTNA** (`STOCKFLOW_APP_NAME`). PDFs: **YTNA AI**. Clay + Intercom design: [DESIGN.md](DESIGN.md).
- Search pane (not OS dropdowns): [SEARCH_MENU.md](SEARCH_MENU.md). Phone: [MOBILE_SEARCH.md](MOBILE_SEARCH.md)
- Page filters (date, account, view): [FILTER_PANE.md](FILTER_PANE.md). Left rail, filter icon, then `>`.

- Session / handoff: [CONTEXT.md](CONTEXT.md)
- Product rules: [SPEC.md](SPEC.md)
- Features + UI: [FEATURES.md](FEATURES.md)
- Screen catalogue: [SCREENS.md](SCREENS.md)
- Architecture: [PLAN.md](PLAN.md)
- Deploy / CI / DR: [deploy.md](deploy.md)
- Hardware: [BUY.md](BUY.md)
- E-invoice: [EINVOICE_PLAN.md](EINVOICE_PLAN.md)
- Pentest notes: [STRIX_SECURITY_REPORT.md](STRIX_SECURITY_REPORT.md)

## Web UI

Login at `/login/` (dashboard at `/`). Warm cream canvas, terracotta primary, keyboard-first: `F2` new entry, `/` search, `Ctrl+P` print.

- **Masters**: customers, suppliers (immutable codes, opening balance, credit days), products with BOM, customised SKUs, rate card/sheets, raw-material prices.
- **Vouchers**: receipt & payment (cash / cheque / UPI / NEFT, "against bill nos.").
- **Transactions**: purchases (raw stock in), production batches (scale PRINTs stream in live), dispatch slips (vehicle-number check, A4 print with QR), bookings (order hold / reserve), GST bills (rate engine, CGST+SGST vs IGST, amount in words).
- **Reports**: sales analysis, stock / negative stock / stock ledger, cost & margin, production loss, booking P&L, dispatch (incl. unbilled filter), pending gate slips, customer/supplier ledgers, GST summary, backup health.
- **Gate**: `/gate/` full-screen QR scan for the gate phone (browser, not a native app).
- **Access**: Company → User Manager. Tick features, reports, and notifications per user. Superusers are full-access owners.

## Run (development)

From the **repo root** (this folder is docs only):

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
# PostgreSQL must be running with a "stockflow" db/user (see below)
./.venv/bin/python manage.py migrate
./.venv/bin/python manage.py createsuperuser
./.venv/bin/python manage.py runserver
```

Database bootstrap:

```sql
CREATE USER stockflow WITH PASSWORD 'stockflow';
CREATE DATABASE stockflow OWNER stockflow;
```

Settings are environment-driven: `STOCKFLOW_DB_*`, `STOCKFLOW_NTFY_URL`, `STOCKFLOW_NTFY_TOPIC_PREFIX`, `STOCKFLOW_NTFY_TOKEN`.

On `dev`, 2FA is off via `dev/local_settings.py`. On `main` that file is absent so production 2FA stays on. See `dev/README.md`.

## Security / two-factor

Owner (superuser) accounts must set up Google Authenticator; first login after enable walks through the QR and prints 10 recovery codes. Other users can switch it on from **Company → My Security**. Accounts with the devices grant see every signed-in browser under **Company → Signed-in Devices** and can sign any of them out.

Failed passwords lock that username+IP after 8 misses for 15 minutes (`429` on `/login/`).

| Variable | Purpose | Default |
| --- | --- | --- |
| `STOCKFLOW_HTTPS` | `1` when served over HTTPS — secure cookies, SSL redirect, HSTS | `0` |
| `STOCKFLOW_SESSION_HOURS` | Idle sign-out for an unattended PC | `12` |
| `STOCKFLOW_TRUSTED_DEVICE_DAYS` | How long "remember this computer" lasts | `30` |
| `STOCKFLOW_TWO_FACTOR_ENABLED` | `0` turns off Google Authenticator entirely | `1` |
| `STOCKFLOW_REQUIRE_OWNER_2FA` | `0` lifts the Owner 2FA requirement | `1` |
| `STOCKFLOW_LOGIN_MAX_ATTEMPTS` | Failed passwords before lockout | `8` |
| `STOCKFLOW_LOGIN_LOCKOUT_MINUTES` | Lockout length | `15` |
| `STOCKFLOW_APP_NAME` | Chrome / login / 2FA issuer label | `YTNA` |

DRF APIs use **session auth only** (CSRF on mutating calls). HTTP Basic is not accepted.

## API

| Endpoint | Caller | Purpose |
| --- | --- | --- |
| `POST /api/scale/print/` | Scale agent | One PRINT: units + weight into the open batch; BOM raw materials auto-deducted |
| `GET/POST /api/gate/lookup/` | Gate mobile | Slip by QR or slip no — preview, no stock change |
| `POST /api/gate/scan/` | Gate mobile | Slip QR token; reduces stock once (idempotent) |
| `POST /api/dispatch/<id>/bill/` | Web | Convert dispatch slip to bill |
| `POST /api/backup/report/` | backup.sh | Record run; triggers ntfy success/failure/reminder push |
| `GET /api/raw-material-price/<code>/history/` | Web | Price timeline + averages |
| `GET /api/booking/default-rate/` | Web | On-hand, reserved, available, unit cost, default rate |
| `POST /api/booking/` | Web | Create + reserve (409 + `shortfalls` if not enough stock) |
| `GET/POST /api/booking/<id>/reserve/` | Web | Retrieve / idempotent reserve |
| `POST /rate/eval/` | Web | Rate engine: resolve inputs + run formulas |
| `GET /bills/party-rates/<party_id>/` | Web | Latest billed rate per product for one customer |
| `GET /utility/einvoice-json/` | Web | Bulk NIC INV-01 ZIP for IRP upload (no live IRN yet) |

All of the above require a logged-in session. `scripts/backup.sh` still sends `Authorization: Token …` if `STOCKFLOW_API_TOKEN` is set, but `rest_framework.authtoken` is not installed — leave the token unset until a dedicated device auth is wired.

## Backups (local Postgres + Aurora DR)

**Live data:** Django `STOCKFLOW_DB_*` → **127.0.0.1** on the instance. Bill / `BillFormat` JSON live in the DB; do not archive invoice PDFs.

**Dumps:** `scripts/backup.sh` (hourly systemd/cron; night **01–07** runs only at **01/03/05/07**):
`pg_dump` from local → archive check → daily restore-test (default hour 03) → SHA-256 → optional pen drive / S3 → Aurora copy → `POST /api/backup/report/`.

| Script | Purpose |
| --- | --- |
| `scripts/db_check.py` | Connectivity smoke test |
| `scripts/bootstrap_instance.sh` | New ECS/EC2: check DB → `migrate` → ready |
| `scripts/restore_dump.sh` | Load a `.dump` into a target DB (DR) |
| `scripts/env/backup.env.example` | Host env template → `/etc/stockflow/backup.env` |

Install timer: copy `scripts/systemd/stockflow-backup.*` and enable `stockflow-backup.timer`, or use `scripts/cron/stockflow-backup.cron`.

Full deploy / merge / rebuild: [deploy.md](deploy.md).

## Notifications

In-app bell + ntfy topics `orflax-entry`, `orflax-dispatch`, `orflax-backup` (and low-stock). Subscribe in the ntfy Android/iOS app pointed at your AWS ntfy server.

## Stack (as shipped)

Python 3.12 · Django 6.1 · Django REST Framework · PostgreSQL 16 · Chart.js · `qrcode` + Pillow · `simpleeval` 1.0.5 (rate formulas).
