# Orflax Stockflow — Features & UI Design

Factory accounting and inventory: masters, vouchers, billing, dispatch (challan), stock, bookings, production, expenses/payroll, and reports — on the web, with weigh-scale production entry and gate-QR dispatch built in.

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
| Products | Standard + per-customer customised SKUs, BOM (composition) lines, raw-material price book. Low-stock from company threshold. Goods type on category |
| Rate engine | Product categories, rate card (global inputs), rate sheet designer (formulas), rate build-up on bill lines |
| Receipt / payment | Mode cash/cheque/UPI/NEFT, reference, "against bills" text, bill-adjust grid, posts to party ledger |
| Purchase vouchers | Invoice, service charges, debit note (± inventory), purchase challan, journal credit note → raw stock / supplier ledger as kind allows |
| Sales vouchers | Invoice, service charges, credit note (± inventory), export invoice, journal debit note, delivery note (dispatch). From scratch or from dispatch slip |
| Dispatch slip | Series `DSyymm####`, party + transport + vehicle (validated), unique QR, gate scan reduces stock; slip ≠ bill |
| Booking | Sale hold (`BKyymm####`) or purchase commitment (`POyymm####`); available = on-hand − reserved; convert to dispatch; material board + booking ledger |
| Production | Batches; open as scale PRINT (10-unit default) **or** manual units+kg; remainder prompt; extra manual tagged `manual` |
| Expenses | Unified ledger: raw material & freight (from purchases), electricity, salary, dihadi, sales commission, other operating. Dashboard + category summary |
| Payroll | Employee master (permanent / temporary / dihadi); twice-monthly salary periods; dihadi daily wage; pay / cancel (never delete) |
| Sales commission | Sales-person master (% / fixed / per-unit); commission entries linked to bills; pay / cancel |
| Ledgers | Party ledger — date, particular, LF, debit, credit, running balance Dr/Cr, opening row, date filter, print |
| Reports | Customer & supplier books, sales & purchase analysis, stock suite, cost/margin, production loss, booking P&L, dispatch, pending gate, GST, expenses, backup health |
| Company | Profile (GSTIN, address, FY serial, salary period days), bill PDF format designer, user manager, 2FA, signed-in devices |
| Notifications | In-app bell + ntfy push: entry, dispatch, backup, low stock, electricity due, salary due |
| Utility | Gate scan page, bulk e-invoice JSON (NIC INV-01 ZIP for portal upload) |

## Screens

### Dashboard
- Stat cards: today's production kg/units, today's gated dispatches, stock value (sale rate), receivables, payables, last verified backup age (red after 36 h).
- Quick actions: book order, dispatch, bill, receipt, production entry; links to pending gate slips and open bookings.
- 12-month sales bar chart, top-5 customers, low-stock list (on-hand below `CompanyProfile.low_stock_threshold`), raw-material average costs, recent activity feed.

### Masters
- **Parties**: instant search grid (Name | Code | City | Phone | Balance), type-ahead / lookup overlay. Form: name, type, GSTIN, state code, phone, city, address, opening balance Dr/Cr, credit days, transport, bank. Print + per-party ledger.
- **Products**: grid with stock levels; form with description + composition table (raw material, qty per unit) + per-party customised variants. **Prices** history for raw-material market/opening rates. Low-stock alerts use the company threshold, not a per-product min.
- **Product categories** (goods type), **units**, **banks**, **purchase accounts**, **purchase other charges**.
- **Rate card** (global copper/PVC etc.) and **rate sheet designer** (category formulas).

### Vouchers
- **Sales** flyout: Sales Invoice · Service Charges Invoice · Credit Note · Credit Note Without Inventory · Delivery Note · Export Invoice · Journal Debit Note.
- **Purchase** flyout: Purchase Invoice · Service Charges Purchase · Debit Note · Debit Note Without Inventory · Purchase Challan · Journal Credit Note. Shortcuts: Ctrl+P / Ctrl+K / Ctrl+H.
- **Receipt** and **Payment**: date, party (lookup), amount, mode (Cash / CHQ NO. / UPI / NEFT), reference, "against bill nos.", bill-adjust grid, note. Series `RCTyymm####` / `PMTyymm####`.

### Transactions
- **Purchase**: supplier, date, supplier bill no., raw-material lines (qty × rate, GST%) + charge lines → stock / ledger / expense sync (freight, material) as kind allows.
- **Dispatch slip**: party, transport, vehicle (validated Indian format), product lines; print A4 slip with QR. Bill is a separate sales voucher (fetch-from-slip or create-bill on the row). Cancel supported.
- **Bill (sales voucher)**: toolbar New/Modify/Delete/Save/Details/Print, line entry strip, other-charges box, live totals. Customer chosen first; picker shows standard + that customer's customised products. Lines carry qty, unit, rate, Dis%, net rate and optional rate build-up (`1.814 * 410 = 743.74` rows that sum into the rate). Last-billed rate defaults per customer/product. Unit cost / margin hint (warns on loss, does not block save). Details holds consignee, G/R no., transporter, banker, weight, bags, CD %. GST split auto (CGST+SGST when party state = company state, else IGST); round-off; amount in words (Indian crore/lakh); A4 print.
- **Bill PDF formats** (Company → Bill PDF Formats, Owner only): master of printable A4 layouts. Edit on the preview page — add a **text box** (move, resize, font, size, bold / italic / underline, alignment, colour, tokens like `{{company_name}}` or `Page {{page}} of {{pages}}`) or a **photo** (move, resize, crop by pan/zoom), drag band edges for header/footer height. Body fills the page and spills to a second sheet with header/footer repeated. Copy formats, mark one default, choose format on the sales voucher.
- **Production**: open batch with **weighing machine** (scale PRINT API, units/PRINT default 10) or **manual** (typed units + kg on the same form). Scale PRINTs stream in on an open batch; extra manual lines (remainder / over 100 kg) stay on the batch page, tagged `manual`. Product profile + print.
- **Booking**: reserve stock against an order (`BKyymm####` sale) or purchase commitment (`POyymm####`); confirm / cancel / convert to dispatch; print. **Material** board: pick product → on-hand, reserved (sale + mfg), available, incoming, shortage, avg cost, purchase history, linked bookings.
- **Booking ledger**: movement / standing view of bookings.

### Expenses
- **Dashboard**: month / today / year totals, pending & overdue; category cards (raw material, freight, electricity, salary, dihadi, commission, other); trend charts; drill into ledger.
- **Expense ledger**: unified reporting rows by source+category; filter by date, status, category; purchase freight/material synced automatically — do not re-enter.
- **Electricity**: bill list, due date, pay / cancel; due/overdue notifications.
- **Employees**: master (permanent / temporary / dihadi), leave (status Left — never delete).
- **Salary**: twice-monthly periods (company-configured start/end/due days), dashboard, entry list, preview, Excel export, pay / cancel. Series `SAL…`.
- **Dihadi**: daily-wage entries (days worked × rate + overtime); series `WAG…`.
- **Sales persons**: area, mobile, commission type (% / fixed / per unit).
- **Commission**: entries optionally linked to bills; pay / cancel.
- **Other expenses**: category/subcategory, payee party optional, attachment, cancel.
- **Expense report** + **Category summary**.

### Reports (date-range filter; print / CSV where applicable)

**Customer**
1. Customer ledger
2. Receivable statement
3. Receivable summary
4. Age analysis
5. Invoice-wise outstanding
6. Customer grading
7. All customer outstanding (days)

**Supplier**
8. Supplier ledger
9. Payable statement
10. Payable summary
11. Age analysis
12. Invoice-wise outstanding
13. All supplier outstanding (days)

**Sales analysis**
14. Sales book
15. Invoice register
16. Product wise (Ctrl+F1)
17. Party wise
18. Party & product wise
19. Forms due statement
20. Credit book
21. Sales man commission
22. Journal debit book

**Purchase analysis**
23. Purchase book
24. Purchase register
25. Product wise (Ctrl+F2)
26. Vendor wise
27. Party & product wise
28. ST-2 register / ST-2 summary
29. Debit book
30. Journal credit book

**Stock**
31. Stock ledger
32. Stock summary
33. Stock on hand (machine vs manual split; negatives highlighted)
34. Stock day book
35. Value analysis
36. Under stock / Over stock
37. Negative stock
38. Aging report

**Other**
39. Production loss — BOM-expected vs actual, yield %
40. Cost & margin — sale rate vs weighted purchase avg / BOM unit cost
41. Booking ledger / Booking profit & loss (booked vs billed)
42. Dispatch report — slips with billing/publish status (unbilled filter; create bill from row)
43. Pending gate slips — published slips not yet scanned
44. GST summary — taxable value + tax by rate
45. Expense report / category summary
46. Backup health — every BackupRun, last verified age, red after 36 h

### Gate (mobile)
- Full-screen camera QR scan → lookup then confirm → giant green OK (party, vehicle shown) or red error; idempotent stock reduction. APIs: `api/gate/lookup`, `api/gate/scan`.

### Security (Company → My Security / Signed-in Devices)
- **Google Authenticator (2FA)**: scan a QR code once, then login asks for the 6-digit code after the password. Mandatory for Owner (superuser) accounts, optional for everyone else.
- **Recovery codes**: 10 one-time codes issued at setup (printable) for a lost phone. Owner can also reset any user's 2FA from the User Manager.
- **Remember this computer**: ticking the box on the code screen trusts that browser for 30 days (`STOCKFLOW_TRUSTED_DEVICE_DAYS`). Any trusted computer can be forgotten again.
- **Signed-in devices** (devices grant or Owner): every browser signed in — user, device, IP, last activity — with remote sign-out, plus each user's 2FA status.

### Access control
- Catalogue in `core/access.py`: feature / report / notification keys on `UserAccess`. Superusers skip grants. Middleware gates by URL name.
- Features include expenses, electricity, employees & salary, sales persons & commission (in addition to masters / vouchers / transactions / utility).
- Notifications grantable: entry, dispatch, backup, stock, electricity, salary.

### Lookup overlays
- Parties, products, accounts, banks use the search overlay (not native `<select>`). Keys: type to filter, ↑↓, Enter, Esc. See [SEARCH_MENU.md](SEARCH_MENU.md).
- Phone `/app/` uses one search-bar chrome and a bottom-sheet picker (name + number). See [MOBILE_SEARCH.md](MOBILE_SEARCH.md).

## UI design

Live in `core/templates/core/base.html`. Tokens and do/don't: [DESIGN.md](DESIGN.md).

- **Warm cream canvas** `#faf6f0`, white surfaces, ink `#111111`. **One** terracotta `#b46a46` primary CTA per viewport. Fin Orange `#ff5600` for badges, chart highlight, link hover only.
- **Layout:** horizontal menubar (Company / Masters / Vouchers / Transactions / Expenses / Reports / Utility) plus icon quick-button toolbar below. Titlebar: brand (Knovera), company name, notification bell, user + Owner badge.
- **Tables:** dense — charcoal header `#5a4b43` (never brand accent), oat zebra, right-aligned numbers, sticky header, totals row pinned. Instant client-side filter box above every grid.
- **Keyboard-first:** Enter advances fields, `F2` new entry, `Ctrl+P` print / purchase invoice, `/` focuses search. All forms save with Enter from the last field.
- **Print views:** separate minimal A4 CSS — slip, GST invoice; ledger and report print layouts.
- **Mobile:** gate scan page + dashboard read-only; ntfy app for push (entry / dispatch / backup / stock / electricity / salary).

## Numbering series

`DSyymm####` dispatch slips · `BKyymm####` sale bookings · `POyymm####` purchase bookings · `RCTyymm####` receipts · `PMTyymm####` payments · `PURyymm####` purchases · `SAL…` / `WAG…` salary & dihadi · expense / electricity / commission serials as minted by each model.

Sales bills use a financial-year series: `26-27/000001` — FY taken from the bill date (April start), serial restarting each year. The office can overwrite the printed number; every bill also carries `bill_uid` (`SB00000001`), minted once and never editable, which is the key the database uses. FY start month, serial width and the first serial of a new year are set in Company Information.

## Out of scope for now (deliberately deferred)

Journal vouchers (full GL), bank reconciliation, trial balance / P&L / balance sheet, quotation book, order book, job work, interest calculations, live GSTZen IRN (bulk JSON export only for now). The models keep clean ledgers so these can be added without rework.
