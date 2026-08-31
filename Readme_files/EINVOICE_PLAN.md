# E-invoice (IRN) + GST billing — implementation plan

Goal: a saved sales bill can be reported to an Invoice Registration Portal (IRP), gets back an IRN and a signed QR, and prints them on the A4 invoice. Nothing about the existing voucher flow changes for the operator except one new button and a status strip.

Scope: B2B sales bills, credit notes, exports / SEZ, and e-way bill Part-A. Purchases are out of scope — supplier e-invoices arrive as documents, they are not generated here.

> Thresholds and deadlines must stay confirmed with the company CA. As of writing: e-invoicing is mandatory for B2B supplies, exports, SEZ and credit/debit notes for taxpayers above ₹5 crore aggregate turnover; B2C is excluded; taxpayers at ₹10 crore and above must report within 30 days of the document date.

## Decisions (locked)

| Question | Answer |
| --- | --- |
| Applies now? | Yes — build for production use. |
| Provider | **GSTZen** (CloudZen Software Labs) — GSP. Docs: https://my.gstzen.in/docs/api/ |
| Scope | Domestic B2B + exports / SEZ + credit notes + e-way bill in the same flow. |
| Until GSTZen live API is wired | **Bulk JSON download** from Utility → upload on the GST / IRP bulk JSON screen. |

### Why GSTZen (not direct NIC)

Direct NIC needs RSA password encrypt + AES session keys and IP whitelisting. GSTZen takes the same NIC INV-01 JSON over a plain HTTPS call with their token / JWT, and they talk to the IRP. Payload builder stays provider-agnostic.

```
core/einvoice/
  payload.py     # Bill -> INV-01 dict  (done, unit tested)
  gstzen.py      # POST generate / cancel / e-way  (not in repo yet)
  __init__.py
```

Credentials (env only, never git):

```bash
EINVOICE_PROVIDER=gstzen
EINVOICE_BASE_URL=https://my.gstzen.in
EINVOICE_GSTZEN_TOKEN=...          # or username/password for JWT
EINVOICE_GSTIN=27...
EINVOICE_SANDBOX=0
```

Auth options GSTZen documents:

- Profile API key as header `Token: <key>`, or
- JWT: `POST /accounts/api/login/token/` → Bearer `access` (~24h) — https://my.gstzen.in/docs/api/jwt-authentication-api

Exact generate / cancel paths: copy from https://my.gstzen.in/docs/api/ → **E-Invoice API Documentation** when wiring the client.

---

## GSTZen account setup (you do this; code waits)

1. Sign up / log in at https://my.gstzen.in/ and add Orflax’s GSTIN.
2. Confirm the plan includes e-invoice API (and e-way bill if needed).
3. On NIC production https://einvoice1.gst.gov.in/ → **API Registration → Create API User** → OTP → **Through GSP** → select **CLOUDZEN SOFTWARE LABS PRIVATE LIMITED (GSTZen)** → create `API_…` username + password. Guide: https://gstzen.in/a/creating-e-invoice-api-login-details-andproviding-it-to-gstzen.html
4. In GSTZen → GSTIN → **E-Invoicing → Configure API Credentials** → paste that NIC username/password (Production).
5. Copy GSTZen API token (or confirm JWT login) into local `.env` (gitignored).
6. For sandbox trials, use a **separate** NIC sandbox user (GSTZen documents Client ID `AAFCC29ERP82ZSO` for CloudZen on https://einv-apisandbox.nic.in/) — never mix sandbox and production credentials.

---

## Interim — Bulk JSON download (now)

Until the live GSTZen generate call is wired, the office can still file e-invoices:

1. **Utility → Bulk e-invoice JSON** lists bills without an IRN.
2. Pre-flight runs on each row (`core/einvoice.preflight`). Ready rows can be selected; blocked rows show plain-language reasons.
3. **Download** builds a ZIP of one NIC INV-01 `.json` file per ready bill (from `build_payload`), named from the invoice number.
4. Operator uploads that ZIP / those files on the GST / IRP **bulk JSON** upload screen.
5. After the portal returns IRNs, paste/update can come later; for now the download is one-way filing help.

This reuses the same payload the GSTZen API will send later — no second schema.

---

## Phase 0 — GST data foundation (done)

Already in the repo:

- `Unit.uqc` + seeded mapping (`KG`→`KGS`, `ROLL`→`ROL`, …)
- `CompanyProfile` legal name + discrete address / city / PIN
- `BillLine` per-line `taxable_amount` / `cgst` / `sgst` / `igst`; header reconciles from lines
- Charge accounts: `einv_treatment` (other charge vs service line) + service HSN / GST %
- `Bill` doc type, supply type, reverse charge, export / e-way fields, IRN result fields, `EInvoiceLog`
- `core/einvoice/payload.py` + preflight + tests in `core/tests.py`

Still to clean in live data before filing: company PIN / address lines, any unit without UQC (e.g. `COIL`), party PIN / GSTIN / HSN gaps.

## Phase 1 — payload builder (done)

See `core/einvoice/payload.py`. INV-01 mapping, credit-note `RefDtls`, export `ExpDtls`, e-way `EwbDtls`, service charges as extra items.

## Phase 1b — Bulk JSON UI (done)

- Route: `/utility/einvoice-json/`
- Menu: Utility → Bulk e-invoice JSON
- Filters: date from / to; optional “ready only”
- POST download → ZIP of ready selected bills
- Grant: `einvoice`

## Phase 2 — GSTZen client (afterwards)

`gstzen.py`: authenticate → `generate(payload)` → parse IRN / AckNo / AckDt / SignedQR / SignedInvoice → `cancel(irn, reason)` → optional e-way endpoints. Log scrubbed traffic to `EInvoiceLog`.

Failures: validation (show preflight / portal message), duplicate IRN (fetch/store), transport (retry; bill stays unreported).

## Phase 3 — voucher workflow UI (afterwards)

Status strip + Generate IRN + lock GST fields after IRN + cancel within 24h + pending/failed report.

## Phase 4 — QR on printed bill (afterwards)

`BillFormat` box type `qr` + tokens `{{irn}}`, `{{ack_no}}`, `{{ack_date}}`.

## Phase 5 — e-way bill (afterwards)

Transporter / vehicle / distance already on the bill; raise with IRN or follow-up call via GSTZen e-way APIs.

## Phase 6 — GSTR-1 reconciliation (afterwards)

GST report B2B section matched by IRN.

## Migrations

E-invoice foundation is `0017` (UQC, company address, line tax, charge einv fields) and `0018` (`Bill` IRN / credit-note / export / e-way + `EInvoiceLog`). Schema since then is up through **`0030`** (unrelated: rate engine, dispatch/bill link, notifications, prices, booking, 2FA, user grants).

## Testing

- Unit tests on `payload.py` (done).
- Bulk ZIP: only ready bills, filenames safe, JSON parses as INV-01.
- Later: GSTZen sandbox generate / cancel / duplicate; QR print scan.
- E-invoicing stays optional when `EINVOICE_PROVIDER` unset.
