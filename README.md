# Orflax Stockflow

Accounting + factory system replacing INTAC: masters, receipts/payments, purchases, GST billing, dispatch slips with gate-QR, production weigh-in, stock, reports with graphs. One Django monolith, one PostgreSQL. Push notifications via self-hosted ntfy. Verified backups to pen drive + S3.

- Session / handoff summary: [CONTEXT.md](CONTEXT.md)
- Product rules: [SPEC.md](SPEC.md)
- Features + UI spec (from the INTAC recordings): [FEATURES.md](FEATURES.md)
- Architecture and decisions: [PLAN.md](PLAN.md)
- Hardware: [BUY.md](BUY.md)

## Web UI

Login at `/` (bright teal theme, keyboard-first: `F2` new entry, `/` search, `Ctrl+P` print).

- **Masters**: customers, suppliers (opening balance, credit days), products with composition (BOM) and live stock.
- **Vouchers**: receipt & payment entry (cash / cheque / UPI / NEFT, "against bill nos.").
- **Transactions**: purchases (raw stock in), production batches (scale PRINTs stream in live), dispatch slips (vehicle-number check, A4 print with QR: slip / bill / both), GST bills (CGST+SGST vs IGST automatic, amount in words).
- **Reports**: sales analysis with chart + CSV, stock report (machine vs manual), stock ledger, customer/supplier ledgers (Dr/Cr running balance), production loss, pending challan, GST summary, backup health.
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
| `STOCKFLOW_REQUIRE_OWNER_2FA` | `0` lifts the Owner 2FA requirement | `1` |

## API

| Endpoint | Caller | Purpose |
| --- | --- | --- |
| `POST /api/scale/print/` | Scale agent | One PRINT: units + weight into the open batch; BOM raw materials auto-deducted |
| `POST /api/gate/scan/` | Gate mobile | Slip QR token; reduces stock once (idempotent) |
| `POST /api/dispatch/<id>/bill/` | Web | Convert dispatch slip to bill |
| `POST /api/backup/report/` | backup.sh | Record run; triggers ntfy success/failure/reminder push |

## Backups

`scripts/backup.sh` (systemd timer at 22:30): pg_dump → archive check → **restore test into a scratch db with row-count comparison** → SHA-256 → pen drive (label `STOCKBAK`) copy with re-read verification → S3 encrypted upload → report to the app, which pushes ntfy: success / FAILED / "insert pen drive". The admin shows every `BackupRun`.

## Notifications

ntfy topics `orflax-entry`, `orflax-dispatch`, `orflax-backup`. Subscribe in the ntfy Android/iOS app pointed at your AWS ntfy server.
