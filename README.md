# Orflax Stockflow

Accounting + factory system: masters, receipts/payments, purchases, GST billing, dispatch slips with gate-QR, production weigh-in, booking/reserve, stock, reports with graphs. One Django monolith, one PostgreSQL (Aurora Writer = source of truth). Push notifications via self-hosted ntfy. Verified dumps to instance volume (+ optional pen drive / S3). Bill PDFs are not stored — Print regenerates from bill + format rows.

- Session / handoff summary: [CONTEXT.md](CONTEXT.md)
- Product rules: [SPEC.md](SPEC.md)
- Features + UI spec: [FEATURES.md](FEATURES.md)
- Architecture and decisions: [PLAN.md](PLAN.md)
- Hardware: [BUY.md](BUY.md)

## Web UI

Login at `/` (bright teal theme, keyboard-first: `F2` new entry, `/` search, `Ctrl+P` print).

- **Masters**: customers, suppliers (immutable codes, opening balance, credit days), products with BOM, customised SKUs, rate card/sheets, raw-material prices.
- **Vouchers**: receipt & payment entry (cash / cheque / UPI / NEFT, "against bill nos.").
- **Transactions**: purchases (raw stock in), production batches (scale PRINTs stream in live), dispatch slips (vehicle-number check, A4 print with QR), bookings (order hold / reserve), GST bills (rate engine, CGST+SGST vs IGST, amount in words).
- **Reports**: sales analysis, stock / negative stock / stock ledger, cost & margin, production loss, booking P&L, dispatch, pending gate slips, customer/supplier ledgers, GST summary, backup health.
- **Gate**: `/gate/` full-screen QR scan for the gate phone.
- **Access**: Company → User Manager. Tick features, reports, and notifications per user. Superusers are full-access owners.

## Run (development)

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

## Security / two-factor

Owner (superuser) accounts must set up Google Authenticator; the first login after this release
walks them through the QR code and prints 10 recovery codes. Other users can
switch it on from **Company → My Security**. Accounts with the devices grant see every signed-in browser under
**Company → Signed-in Devices** and can sign any of them out.

| Variable | Purpose | Default |
| --- | --- | --- |
| `STOCKFLOW_HTTPS` | `1` when served over HTTPS — turns on secure cookies | `0` |
| `STOCKFLOW_SESSION_HOURS` | Idle sign-out for an unattended PC | `12` |
| `STOCKFLOW_TRUSTED_DEVICE_DAYS` | How long "remember this computer" lasts | `30` |
| `STOCKFLOW_TWO_FACTOR_ENABLED` | `0` turns off Google Authenticator entirely | `1` |
| `STOCKFLOW_REQUIRE_OWNER_2FA` | `0` lifts the Owner 2FA requirement | `1` |

## API

| Endpoint | Caller | Purpose |
| --- | --- | --- |
| `POST /api/scale/print/` | Scale agent | One PRINT: units + weight into the open batch; BOM raw materials auto-deducted |
| `POST /api/gate/scan/` | Gate mobile | Slip QR token; reduces stock once (idempotent) |
| `POST /api/dispatch/<id>/bill/` | Web | Convert dispatch slip to bill |
| `POST /api/backup/report/` | backup.sh | Record run; triggers ntfy success/failure/reminder push |

## Backups (Aurora + instance volume)

**Live data:** Django `STOCKFLOW_DB_*` → Aurora Writer. Bill / `BillFormat` JSON live in the DB; do not archive invoice PDFs.

**Dumps:** `scripts/backup.sh` (hourly systemd/cron; night **01–07** runs only at **01/03/05/07**):
`pg_dump` from Aurora → archive check → daily restore-test (default hour 03) → SHA-256 → optional pen drive / S3 → `POST /api/backup/report/`.

| Script | Purpose |
| --- | --- |
| `scripts/db_check.py` | Connectivity smoke test |
| `scripts/bootstrap_instance.sh` | New ECS/EC2: check DB → `migrate` → ready |
| `scripts/restore_dump.sh` | Load a `.dump` into a target DB (DR) |
| `scripts/env/backup.env.example` | Host env template → `/etc/stockflow/backup.env` |

Install timer: copy `scripts/systemd/stockflow-backup.*` and enable `stockflow-backup.timer`, or use `scripts/cron/stockflow-backup.cron`.

## Notifications

ntfy topics `orflax-entry`, `orflax-dispatch`, `orflax-backup`. Subscribe in the ntfy Android/iOS app pointed at your AWS ntfy server.
