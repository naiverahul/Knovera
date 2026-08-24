# Orflax Stockflow — Features & UI Design

Replaces INTAC Accounting for daily work: masters, vouchers, billing, dispatch (challan), stock, and reports — on the web, with the weigh-scale entry and gate-QR dispatch built in. Analyzed from the two INTAC screen recordings (14 Aug 2026).

## Decisions (locked with the owner)

| Decision | Choice |
| --- | --- |
| QR codes | On dispatch slips only; gate scan reduces stock |
| Accounting depth | Business level: bills, purchases, receipts, payments, party ledgers, GST summary. No journal/trial-balance/balance-sheet for now |
| GST invoices | Full tax-invoice format from day 1 (GSTIN, HSN, CGST/SGST/IGST split, round-off, amount in words) |
| INTAC data | Import masters + opening balances (INTAC stores Access `.mdb` files — see Import) |
| Users | Per-user feature / report / notification grants (User Manager). Superusers = full access |
| Theme | Bright light UI, teal accent |

## Module map (INTAC → Stockflow)

| INTAC screen (from videos) | Stockflow |
| --- | --- |
| Customer / Supplier entry (opening bal, credit days, bank, transport, contact, city, GSTIN) | Party master, `party_type` customer/supplier/both, opening balance, credit days |
| Product entry with tabs Description / Packing / **Composition** / Product Logs, min-max levels | Product master with BOM (composition) lines, min-level for low-stock alerts |
| Receipt Entry (Cash/Bank, cheque no, cash balance, bill adjust grid: Bill No, Bill Date, Bill Amt, Due Amt, Adjust, Through) | Receipt voucher: mode cash/cheque/UPI/NEFT, reference, "against bills" text, posts to customer ledger |
| Payment Entry (same layout) | Payment voucher for suppliers |
| Purchase | Purchase entry: supplier + raw-material lines → raw stock in + supplier ledger credit |
| Sales / Bill | INTAC-style sales voucher, financial-year series `26-27/000001` (editable) + fixed internal id, choice of A4 PDF format (multi-page), from scratch or one click from a dispatch slip |
| Challan | Dispatch slip, series `DSyymm####`, party + transport + vehicle number (validated), unique QR, gate scan reduces stock |
| Pending Challan Book | Pending slips list (gated but unbilled → convert to bill) |
| Customer/Supplier Ledger (Date, Particular, LF, Debit, Credit, Balance with Dr/Cr header) | Party ledger, same columns, opening balance row, running balance, date filter, print |
| Sales Analysis / Graphs | Sales report by party / product / month with charts |
| Stock Reports | Stock on hand (units + kg, machine vs manual), stock ledger (every movement) |
| GST Summary | Outward supplies grouped by GST rate for a period |
| Company Information | Company profile: name, GSTIN, address, state code, bank details (printed on invoices) |
| User Manager access-rights matrix | Tick list of features, reports, notifications (`UserAccess.keys`) |
| — (new) | Production entry batches (scale PRINT, 10-unit default, remainder prompt), production loss report, backup health, ntfy push notifications |

## Screens

### Dashboard (replaces the world-map home)
- Stat cards: today's production kg, today's dispatches, stock value, receivables total.
- 12-month sales bar chart, top-5 customers, low-stock list (below product min level), recent activity feed, last verified backup age.

### Masters
- **Parties**: INTAC-style instant search grid (Name | Code | City | Phone | Balance), type-ahead filter by name/city exactly like the video's customer picker. Form: name, type, GSTIN, state code, phone, city, address, opening balance Dr/Cr, credit days.
- **Products**: grid with stock levels; form with description fields + composition table (raw material, kg per unit) + min level.

### Vouchers
- **Receipt** and **Payment**: date, party (type-ahead), amount, mode (Cash / CHQ NO. / UPI / NEFT), reference, "against bill nos." field, note. Voucher series `RCTyymm####` / `PMTyymm####`.

### Transactions
- **Purchase**: supplier, date, supplier bill no., raw-material lines (kg × rate, GST%) → stock + ledger.
- **Dispatch slip**: party, transport, vehicle (validated Indian format), product lines; print A4 slip with QR; slip / bill / both.
- **Bill (sales voucher)**: same INTAC shell as Purchase — toolbar New/Modify/Delete/Save/Details/Print, line entry strip, other-charges box, live totals. Lines carry qty, unit, rate, Dis%, net rate and an optional rate build-up (`1.814 * 410 = 743.74` rows that sum into the rate). Details holds consignee, G/R no., transporter, banker, weight, bags, CD %. GST split auto (CGST+SGST when party state = company state, else IGST); round-off; amount in words (Indian crore/lakh); A4 print.
- **Bill PDF formats** (Company → Bill PDF Formats, Owner only): a master of printable A4 layouts. Each format is edited on the preview page itself — add a **text box** (move, resize, font, size, bold / italic / underline, alignment, colour, tokens like `{{company_name}}` or `Page {{page}} of {{pages}}`) or a **photo** (move, resize, and crop by panning/zooming the picture inside its box), and drag the band edge to set header and footer height. The middle is the bill body — customer block, item table, totals, amount in words — which fills the page and spills onto a second sheet automatically, with the header and footer repeated. Make as many formats as you like (copy an existing one), mark one default, and choose the format on the sales voucher when you make the bill.
- **Production**: open batch (product, station, units/PRINT default 10) → scale PRINTs stream in → close with remainder prompt; manual entry tagged `manual` with reason.

### Reports (all: date-range filter, print view, CSV export)
1. Sales analysis — by party, by product, by month; bar + line charts.
2. Stock report — on-hand per product; machine vs manual entry split.
3. Stock ledger — filterable movement list (production, BOM consumption, dispatch, purchase, adjustment).
4. Customer ledger / Supplier ledger — INTAC columns, running balance, closing Dr/Cr.
5. Pending challan book — gated-not-billed slips, one-click convert.
6. Production loss — BOM-expected raw consumption vs actual, yield %.
7. GST summary — taxable value + tax by rate for the period.
8. Backup health — every BackupRun, last verified age, red after 36 h.

### Gate (mobile)
- Full-screen camera QR scan → giant green OK (party, vehicle shown) or red error; idempotent.

### Security (Company → My Security / Signed-in Devices)
- **Google Authenticator (2FA)**: scan a QR code once, then login asks for the 6-digit code after the password. Mandatory for Owner (superuser) accounts, optional for everyone else.
- **Recovery codes**: 10 one-time codes issued at setup (printable) for a lost phone. Owner can also reset any user's 2FA from the User Manager.
- **Remember this computer**: ticking the box on the code screen trusts that browser for 30 days (`STOCKFLOW_TRUSTED_DEVICE_DAYS`), so office PCs are not asked every time. Any trusted computer can be forgotten again.
- **Signed-in devices** (devices grant or Owner): every browser signed in to the company account — user, device, IP, last activity — with remote sign-out, plus each user's 2FA status. Users see their own list under My Security.

## UI design

- **Bright light theme.** White surfaces, near-black text, **teal `#0d9488`** accent for primary buttons, active nav, links, focus rings. Amber for pending, red for overdue/failed, green for OK.
- **Layout:** left sidebar (Dashboard / Masters / Vouchers / Purchase / Production / Dispatch / Billing / Reports / Settings), collapsible groups exactly in INTAC menu order so staff feel at home. Top bar: global search (party or bill no.), company name, user + role badge.
- **Tables:** dense, INTAC-inspired — teal header band (modern take on the yellow), zebra rows, right-aligned numbers, sticky header, totals row pinned. Instant client-side filter box above every grid.
- **Keyboard-first:** Enter advances fields, `F2` new entry (matches INTAC's F2-New), `Ctrl+P` print, `/` focuses search. All forms save with Enter from the last field.
- **Print views:** separate minimal A4 CSS — slip, GST invoice, both; ledger and report print layouts.
- **Mobile:** gate scan page + dashboard read-only; ntfy app for push (entry / dispatch / backup topics).

## INTAC import

INTAC keeps company data in Access `.mdb` files (`Ledger1.mdb` / `ORFLAX-23-24` folder). The file has **no** dispatch slips, customised products, or bill PDF layouts — Stockflow seeds those as empty / default.

**In:** sundry debtors + creditors (`ACCMST` groups BA025 / BL023), product master + BOM (`Products` / `PRODDETS`), ledger closing as opening balance (`ldgr` Dr−Cr), company phone + Delhi state 07, sales series (`series` `26-27/0025`).

**Out (on purpose):** historical SALE / PURC / RECEIPT / PAYMENTS vouchers (archive stays in the `.mdb`), GL accounts (cash, VAT, purchase, sales), INTAC users/passwords, `Stkval` stock unless `--stock-machine` is set (that table mixes other PCs).

```bash
./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb --dry-run
./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb
# optional, after a physical count:
./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb --stock-machine NTC-PC
```

1. Copy the `.mdb` onto this machine. Do not commit it.
2. `import_intac --dry-run` — check customer/supplier counts and ₹ receivables / payables.
3. Live import (idempotent via `Party.intac_accid` / `Product.intac_prodid`).
4. Before go-live: party ledger totals must match INTAC to the rupee. Fill GSTIN / HSN (INTAC left them blank). Set company GSTIN in Company Information. Count stock or pass `--stock-machine`.
5. First new bill continues the INTAC series (`26-27/0025` with 4-digit width). Dispatch, bookings, customised SKUs start empty.

## Numbering series

`DSyymm####` dispatch slips · `RCTyymm####` receipts · `PMTyymm####` payments · `PURyymm####` purchases.

Sales bills use the INTAC financial-year series instead: `26-27/000001` — FY taken from the bill date (April start), serial restarting each year. The office can overwrite the printed number; every bill also carries `bill_uid` (`SB00000001`), minted once and never editable, which is the key the database uses. FY start month, serial width and the first serial of a new year are set in Company Information — set the first serial to continue an existing INTAC run (e.g. 8636).

## Out of scope for now (INTAC has, deliberately deferred)

Journal vouchers, bank reconciliation, trial balance / P&L / balance sheet, quotation book, order book, job work, interest calculations. The models keep clean ledgers so these can be added without rework.
