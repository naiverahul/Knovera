# E-invoice (IRN) + GST billing — implementation plan

Goal: a saved sales bill can be reported to an Invoice Registration Portal (IRP), gets back an IRN and a signed QR, and prints them on the A4 invoice. Nothing about the existing voucher flow changes for the operator except one new button and a status strip.

Scope: B2B sales bills, credit notes, and optionally Part-A of the e-way bill. Purchases are out of scope — supplier e-invoices arrive as documents, they are not generated here.

> Thresholds and deadlines below are the current understanding and must be confirmed with the company CA before go-live. As of writing: e-invoicing is mandatory for B2B supplies, exports, SEZ and credit/debit notes for taxpayers above ₹5 crore aggregate turnover; B2C is excluded; taxpayers at ₹10 crore and above must report within 30 days of the document date.

## Decision — how we talk to the IRP

| Option | What it means | Verdict |
| --- | --- | --- |
| **Direct NIC API** | Free. Register for API access on the e-invoice portal. Every call is wrapped in crypto: RSA-encrypt the password with NIC's public key to get an AuthToken + session key (SEK, valid 6 h), then AES-encrypt each payload with the SEK. Sandbox at `einv-apisandbox.nic.in` needs its own registration. | Build against this first — it is the reference behaviour and costs nothing to test. |
| **GSP / ASP** (ClearTax, Masters India, IRIS, Cygnet, Zoho…) | Plain REST with an API key. They handle encryption, retries, IRP failover, and usually e-way bill in the same account. Per-invoice pricing. | Recommended for production on a single-company install. |

The payload is identical either way, so the client is written behind one interface and the provider is a setting:

```
core/einvoice/
  payload.py    # Bill  -> INV-01 dict  (provider independent, pure function, unit tested)
  base.py       # Provider interface: generate(payload) / cancel(irn, reason) / fetch(irn)
  nic.py        # Direct NIC: RSA auth, SEK/AES envelope, token cache
  gsp.py        # Generic REST provider driven by settings (base url, key, header names)
  __init__.py   # get_provider() from settings.EINVOICE
```

Credentials live in environment variables (never in the database, never in git): `EINVOICE_PROVIDER`, `EINVOICE_BASE_URL`, `EINVOICE_GSTIN`, `EINVOICE_USERNAME`, `EINVOICE_PASSWORD`, `EINVOICE_CLIENT_ID`, `EINVOICE_CLIENT_SECRET`. A `sandbox` flag switches base URLs so nobody files a test invoice against production by accident.

## Phase 0 — GST data foundation

The IRP rejects a payload for data problems long before it looks at the business logic. These gaps have to close first; each is small on its own.

**Line-level tax becomes authoritative.** Today `Bill.recompute_totals()` derives tax largely at header level and splits it into `cgst`/`sgst`/`igst`. The IRP validates each item's `AssAmt`, `GstRt` and tax amounts, then cross-checks the header totals against the sum of the lines with a ±1 rupee tolerance. So `BillLine` gains stored `taxable`, `cgst_amt`, `sgst_amt`, `igst_amt`, computed per line, and the header becomes their sum plus round-off. This is the single biggest change in the plan and the one that most affects existing screens.

**Other Charges mapping.** Charge rows currently fold into the tax/total maths. In INV-01 they are either `OthChrg` (non-taxable, header or item level) or an item in their own right if they attract GST. Each `PurchaseChargeAccount` needs a flag saying which it is.

**UQC on units.** `Unit.code` holds `KG`, `G`, `ML`, `ROLL`, `PAIR`; the IRP only accepts the government UQC list (`KGS`, `GMS`, `MLT`, `ROL`, `PRS`, `NOS`, `PCS`, `MTR`, `LTR`, `BOX`, `SET`, `BAG`, `DOZ`, …). Add `Unit.uqc` with a data migration mapping the seeded standards, and require it on any unit used in billing.

**HSN.** Mandatory, six digits for most turnover bands. Add a validator on `Product.hsn_code` and a report of products missing or short on HSN, so the list can be cleaned before the first live invoice.

**Seller identity.** `CompanyProfile` has `name`, `gstin`, `state_code` and a free-text `address`. The schema needs discrete `Addr1`, `Addr2`, `Loc` (city), `Pin` and `Stcd`, plus legal name vs trade name. Add those fields; keep the free-text address for printing.

**Buyer identity.** `Party` already has `gstin`, `state_code`, `city`, `pin`, `address_line1`. Add validation at bill save: a B2B e-invoice needs a syntactically valid 15-character GSTIN, a state code, and a PIN. The GSTIN can be verified live against the IRP's taxpayer-details API and cached on the party.

**Credit notes.** The app cannot issue one today. Since an e-invoice can only be cancelled within 24 hours and never edited, a credit note document type is a hard requirement for live use — otherwise a mistake found on day two has no legal remedy in the system.

## Phase 1 — the payload builder

`payload.py` turns a `Bill` into the INV-01 dict. Pure function, no network, fully unit-testable against saved fixtures. Mapping:

| INV-01 | Source |
| --- | --- |
| `Version` | constant (`1.1`) |
| `TranDtls.TaxSch` / `SupTyp` / `RegRev` | `GST` / `B2B` (later `SEZWP`, `EXPWP`) / reverse-charge flag on the bill |
| `DocDtls.Typ` / `No` / `Dt` | `INV` or `CRN` / `Bill.bill_no` / `bill_date` as `dd/mm/yyyy` |
| `SellerDtls.*` | `CompanyProfile` (new discrete address fields) |
| `BuyerDtls.*`, `POS` | `Bill.party`; `POS` = buyer state code |
| `ShipDtls.*` | consignee block already on the bill, when it differs from the buyer |
| `ItemList[].PrdDesc` / `HsnCd` / `Qty` / `Unit` | `BillLine.description` / `hsn_code` / `units` / `unit.uqc` |
| `ItemList[].UnitPrice` / `TotAmt` / `Discount` / `AssAmt` | `rate` (3 dp) / gross / discount / taxable |
| `ItemList[].GstRt` / `IgstAmt` / `CgstAmt` / `SgstAmt` | `gst_percent` and the new per-line tax fields |
| `ItemList[].TotItemVal` | `AssAmt` + taxes + item-level `OthChrg` |
| `ValDtls.*` | bill header: `taxable`, `cgst`, `sgst`, `igst`, other charges, `round_off`, `grand_total` |
| `EwbDtls.*` | transporter, vehicle, distance from the details overlay (Phase 5) |

Non-obvious rules the builder must enforce: invoice number ≤ 16 characters, alphanumeric plus `/` and `-`, not starting with `0`, `/` or `-` (the existing `26-27/000001` is fine); amounts at 2 decimals and unit price at 3; `AssAmt = TotAmt − Discount`; header totals reconciling with the line sums within ±1; `IgstOnIntra` only for the rare intra-state IGST case.

The builder also runs a **pre-flight check** that returns a list of human-readable problems ("party has no PIN", "line 3 has no HSN") so the operator sees them in the voucher instead of a raw IRP error code.

## Phase 2 — the IRP client

`nic.py` implements: fetch public key → RSA-encrypt password → `POST /eivital/v1.04/auth` → cache AuthToken + SEK until expiry → AES-encrypt payloads → `POST /eicore/v1.03/Invoice` to generate, plus get-by-IRN and cancel endpoints. Exact API versions get confirmed against the live sandbox documentation rather than hardcoded from memory; they are settings.

Everything the IRP returns is stored verbatim — the signed invoice and signed QR are legal artefacts, not derived data. Every request and response (with credentials scrubbed) is written to an `EInvoiceLog` row so a dispute can be traced.

Failures split into three buckets, handled differently: **validation errors** (fix the data, retry), **duplicate IRN** (the IRP already has it — fetch and store it rather than erroring), and **transport failures** (retry with backoff; the bill stays valid and unreported meanwhile).

## Phase 3 — workflow and UI

New `Bill` fields: `irn`, `ack_no`, `ack_date`, `signed_invoice`, `signed_qr`, `ewb_no`, `ewb_valid_till`, `einv_status` (`not_required` / `pending` / `generated` / `cancelled` / `failed`), `einv_error`, `einv_cancelled_at`.

On the sales voucher, a status strip next to the toolbar shows the state, and a **Generate IRN** button appears once the bill is saved and passes pre-flight. Generation is synchronous with a spinner (the IRP normally answers in a second or two) and falls back to a retry queue if it times out. Once an IRN exists the bill's GST-relevant fields lock — the only routes are cancel-within-24-hours or a credit note.

Two supporting screens: a **pending / failed e-invoices** report (anything unreported past its deadline is red), and a **cancel** action that takes an IRP reason code and blocks itself after the 24-hour window.

## Phase 4 — IRN and QR on the printed bill

`BillFormat` already has `text` and `image` boxes edited on the preview page. Add a third box type, `qr`, that renders the signed QR at print time (generated server-side with the existing `qrcode` dependency, from `Bill.signed_qr`), plus new tokens `{{irn}}`, `{{ack_no}}`, `{{ack_date}}` for the text boxes. Existing formats are untouched; the operator drags a QR box onto the header of whichever formats need it. On a bill with no IRN the box renders as an empty placeholder in the designer and prints nothing.

## Phase 5 — e-way bill (optional, same trip)

If the bill carries transporter ID, vehicle number and distance, the same generate call returns an EWB number and validity. Otherwise it can be raised later from the stored IRN. Reuses the transport fields already in the details overlay.

## Phase 6 — GSTR-1 reconciliation

The IRP auto-populates GSTR-1, but the filing still has to be checked against our books. Extend the existing GST report with a B2B section matched by IRN, showing anything reported-but-not-in-books or in-books-but-unreported for the period.

## Migrations

1. `Unit.uqc` + data migration for the seeded standards.
2. `CompanyProfile` discrete address / legal name / trade name / PIN.
3. `BillLine` per-line tax columns + backfill from existing bills.
4. `PurchaseChargeAccount.othchrg_kind`.
5. `Bill` e-invoice columns; `EInvoiceLog` model.
6. Credit note document type on `Bill`.

## Testing

- Unit tests on `payload.py` against saved bill fixtures, asserting the reconciliation rules the IRP enforces.
- The NIC sandbox end to end: generate, fetch, cancel, duplicate-IRN, and a deliberately invalid payload for each pre-flight message.
- A print test that the QR on the PDF scans and decodes to the signed JWT.
- The existing smoke tests keep passing with `EINVOICE_PROVIDER` unset — e-invoicing must be entirely optional for a fresh install.

## Open questions

1. Company aggregate turnover — does e-invoicing apply now, or are we building ahead of the threshold? Decides Phase 0 urgency.
2. GSP already engaged, or start on the NIC sandbox?
3. Are there exports or SEZ sales, or B2B domestic only? Exports add `ExpDtls` and a different supply type.
4. Is the e-way bill wanted in the same flow, or handled separately today?
5. Who holds the IRP API credentials, and does the factory box have reliable outbound internet at invoicing time?
