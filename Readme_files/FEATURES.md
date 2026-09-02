# Orflax Stockflow — Features & UI Design

Factory accounting and inventory: masters, vouchers, billing, dispatch (challan), stock, and reports — on the web, with weigh-scale production entry and gate-QR dispatch built in.

Chrome brand: **Knovera**. Full token contract: [DESIGN.md](DESIGN.md).

## Decisions (locked with the owner)

| Decision | Choice |
| --- | --- |
| QR codes | On dispatch slips only; gate scan reduces stock |
| Accounting depth | Business level: bills, purchases, receipts, payments, party ledgers, GST summary. No journal/trial-balance/balance-sheet for now |
| GST invoices | Full tax-invoice format from day 1 (GSTIN, HSN, CGST/SGST/IGST split, round-off, amount in words) |
| Users | Per-user feature / report / notification grants (User Manager). Superusers = full access |
| Theme | Clay terracotta + Intercom cream (`#b46a46` primary, `#faf6f0` canvas). Not teal. |

## Modules

| Area | Stockflow |
| --- | --- |
| Customers / suppliers | Party master, `party_type` customer/supplier/both, immutable codes (`CUST…` / `SUP…`), opening balance, credit days, GSTIN, transport, bank |
| Products | Standard + per-customer customised SKUs, BOM (composition) lines, raw-material price book. Low-stock from company threshold |
| Rate engine | Product categories, rate card (global inputs), rate sheet designer (formulas), rate build-up on bill lines |
| Receipt / payment | Mode cash/cheque/UPI/NEFT, reference, "against bills" text, bill-adjust grid, posts to party ledger |
| Purchase | Supplier + raw-material lines → raw stock in + supplier ledger credit |
| Sales / bill | Voucher shell (New/Modify/Delete/Save/Details/Print), FY series `26-27/000001` (editable) + fixed `bill_uid`, multi-page A4 PDF formats, from scratch or from dispatch slip |
| Dispatch slip | Series `DSyymm####`, party + transport + vehicle (validated), unique QR, gate scan reduces stock; slip ≠ bill |
| Booking | Order hold / reserve overlay (`BKyymm####`); available = on-hand − reserved; convert to dispatch when ready |
| Production | Batches; open as scale PRINT (10-unit default) **or** manual units+kg; remainder prompt; extra manual tagged `manual` |
| Ledgers | Party ledger — date, particular, LF, debit, credit, running balance Dr/Cr, opening row, date filter, print |
| Reports | Sales analysis, stock, negative stock, stock ledger, cost & margin, production loss, booking P&L, dispatch, pending gate slips, GST summary, backup health |
| Company | Profile (GSTIN, address, FY serial settings), bill PDF format designer, user manager, 2FA, signed-in devices |
| Notifications | In-app bell feed + ntfy push (entry, dispatch, backup, low stock) |
| Utility | Gate scan page, bulk e-invoice JSON (NIC INV-01 ZIP for portal upload) |

## Screens

### Dashboard
- Stat cards: today's production kg, today's dispatches, stock value, receivables total.
- 12-month sales bar chart, top-5 customers, low-stock list (on-hand below `CompanyProfile.low_stock_threshold`), raw-material average costs, recent activity feed, last verified backup age.

### Masters
- **Parties**: instant search grid (Name | Code | City | Phone | Balance), type-ahead filter. Form: name, type, GSTIN, state code, phone, city, address, opening balance Dr/Cr, credit days, transport, bank.
- **Products**: grid with stock levels; form with description fields + composition table (raw material, qty per unit) + per-party customised variants. **Prices** screen for raw-material market/opening rates. Low-stock alerts use the company threshold, not a per-product min.
- **Product categories**, **units**, **banks**, **purchase accounts**, **purchase other charges**.
- **Rate card** (global copper/PVC etc.) and **rate sheet designer** (category formulas).

### Vouchers
- **Receipt** and **Payment**: date, party (type-ahead), amount, mode (Cash / CHQ NO. / UPI / NEFT), reference, "against bill nos." field, note. Voucher series `RCTyymm####` / `PMTyymm####`.

### Transactions
- **Purchase**: supplier, date, supplier bill no., raw-material lines (qty × rate, GST%) → stock + ledger.
- **Dispatch slip**: party, transport, vehicle (validated Indian format), product lines; print A4 slip with QR. Bill is a separate sales voucher (fetch-from-slip or create-bill on the row).
- **Bill (sales voucher)**: toolbar New/Modify/Delete/Save/Details/Print, line entry strip, other-charges box, live totals. Customer chosen first; picker shows standard + that customer's customised products. Lines carry qty, unit, rate, Dis%, net rate and optional rate build-up (`1.814 * 410 = 743.74` rows that sum into the rate). Last-billed rate defaults per customer/product. Unit cost / margin hint (warns on loss, does not block save). Details holds consignee, G/R no., transporter, banker, weight, bags, CD %. GST split auto (CGST+SGST when party state = company state, else IGST); round-off; amount in words (Indian crore/lakh); A4 print.
- **Bill PDF formats** (Company → Bill PDF Formats, Owner only): master of printable A4 layouts. Edit on the preview page — add a **text box** (move, resize, font, size, bold / italic / underline, alignment, colour, tokens like `{{company_name}}` or `Page {{page}} of {{pages}}`) or a **photo** (move, resize, crop by pan/zoom), drag band edges for header/footer height. Body fills the page and spills to a second sheet with header/footer repeated. Copy formats, mark one default, choose format on the sales voucher.
- **Production**: open batch with **weighing machine** (scale PRINT, units/PRINT default 10) or **manual** (typed units + kg on the same form). Scale PRINTs stream in on an open batch; extra manual lines (remainder / over 100 kg) stay on the batch page, tagged `manual`.
- **Booking**: reserve stock against an order (`BKyymm####`); create dispatch from booking; fulfilled on gate scan.

### Reports (all: date-range filter, print view, CSV export)
1. Sales analysis — by party, by product, by month; bar + line charts.
2. Stock report — on-hand per product; machine vs manual entry split; negative rows highlighted.
3. Negative stock — products with ledger balance below zero.
4. Stock ledger — filterable movement list (production, BOM consumption, dispatch, purchase, adjustment).
5. Customer ledger / Supplier ledger — date, particular, LF, debit, credit, running balance, closing Dr/Cr.
6. Cost & margin — sale rate vs weighted purchase avg / BOM unit cost.
7. Production loss — BOM-expected raw consumption vs actual, yield %.
8. Booking profit / loss — booked rate vs billed sold rate.
9. Dispatch report — all slips with billing/publish status (unbilled filter = pending challan; create bill from the row).
10. Pending gate slips — draft slips not yet scanned at gate.
11. GST summary — taxable value + tax by rate for the period.
12. Backup health — every BackupRun, last verified age, red after 36 h.

### Gate (mobile)
- Full-screen camera QR scan → lookup then confirm → giant green OK (party, vehicle shown) or red error; idempotent stock reduction.

### Security (Company → My Security / Signed-in Devices)
- **Google Authenticator (2FA)**: scan a QR code once, then login asks for the 6-digit code after the password. Mandatory for Owner (superuser) accounts, optional for everyone else.
- **Recovery codes**: 10 one-time codes issued at setup (printable) for a lost phone. Owner can also reset any user's 2FA from the User Manager.
- **Remember this computer**: ticking the box on the code screen trusts that browser for 30 days (`STOCKFLOW_TRUSTED_DEVICE_DAYS`). Any trusted computer can be forgotten again.
- **Signed-in devices** (devices grant or Owner): every browser signed in — user, device, IP, last activity — with remote sign-out, plus each user's 2FA status.

## UI design

Live in `core/templates/core/base.html`. Tokens and do/don't: [DESIGN.md](DESIGN.md).

- **Warm cream canvas** `#faf6f0`, white surfaces, ink `#111111`. **One** terracotta `#b46a46` primary CTA per viewport. Fin Orange `#ff5600` for badges, chart highlight, link hover only.
- **Layout:** horizontal menubar (Company / Masters / Vouchers / Transactions / Reports / Utility) plus icon quick-button toolbar below. Titlebar: brand (Knovera), company name, notification bell, user + Owner badge.
- **Tables:** dense — charcoal header `#5a4b43` (never brand accent), oat zebra, right-aligned numbers, sticky header, totals row pinned. Instant client-side filter box above every grid.
- **Keyboard-first:** Enter advances fields, `F2` new entry, `Ctrl+P` print, `/` focuses search. All forms save with Enter from the last field.
- **Print views:** separate minimal A4 CSS — slip, GST invoice; ledger and report print layouts.
- **Mobile:** gate scan page + dashboard read-only; ntfy app for push (entry / dispatch / backup / stock topics).

## Numbering series

`DSyymm####` dispatch slips · `BKyymm####` bookings · `RCTyymm####` receipts · `PMTyymm####` payments · `PURyymm####` purchases.

Sales bills use a financial-year series: `26-27/000001` — FY taken from the bill date (April start), serial restarting each year. The office can overwrite the printed number; every bill also carries `bill_uid` (`SB00000001`), minted once and never editable, which is the key the database uses. FY start month, serial width and the first serial of a new year are set in Company Information.

## Out of scope for now (deliberately deferred)

Journal vouchers, bank reconciliation, trial balance / P&L / balance sheet, quotation book, order book, job work, interest calculations, live GSTZen IRN (bulk JSON export only for now). The models keep clean ledgers so these can be added without rework.
