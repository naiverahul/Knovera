# YTNA screens

Every HTML page in the web app. Source of truth: `stockflow/urls.py` + `core/templates/core/`. Chrome brand **YTNA** (PDFs stamp **YTNA AI**). Feature grants live in Company → User Manager (`core/access.py`). Superusers see everything.

**Not listed as screens:** JSON/POST APIs (`/api/…`), CSRF-only actions (delete, pay, cancel, revoke), file downloads (CSV, Excel, ZIP). Those sit under the page that calls them.

| Chrome | URL | What |
| --- | --- | --- |
| Desktop ERP | `/` after login | Menubar + toolbar (`core/templates/core/base.html`) |
| Mobile SPA | `/app/` | Hash routes (`core/static/core/mobile/app.js`) |
| Gate phone | `/gate/` | Camera QR → stock out |

Keyboard (desktop): `F2` new on list pages, `/` focus filter, `Ctrl+P` / `Ctrl+K` / `Ctrl+H` new purchase invoice / debit / challan, `Ctrl+F1` product-wise sales, `Ctrl+F2` product-wise purchase. Master pickers are the Lookup overlay, not OS dropdowns — [SEARCH_MENU.md](SEARCH_MENU.md). Phone `/app/` search bar + sheet — [MOBILE_SEARCH.md](MOBILE_SEARCH.md).

---

## Index

1. [Auth & security](#1-auth--security)
2. [Company](#2-company)
3. [Dashboard](#3-dashboard)
4. [Masters](#4-masters)
5. [Vouchers](#5-vouchers)
6. [Transactions](#6-transactions)
7. [Expenses & payroll](#7-expenses--payroll)
8. [Reports](#8-reports)
9. [Utility](#9-utility)
10. [Notifications](#10-notifications)
11. [Print sheets](#11-print-sheets)
12. [Mobile app](#12-mobile-app)

---

## 1. Auth & security

### Login

| | |
| --- | --- |
| URL | `/login/` |
| Template | `login.html` (desktop) or `mobile/login.html` when next path is `/app/` |
| Grant | Public |

Username + password. Show/hide password. Failed passwords lock that username+IP after 8 misses for 15 minutes. After success: 2FA if enrolled, then `/choose/` unless the browser already remembered Mobile vs Desktop.

### Two-factor verify

| | |
| --- | --- |
| URL | `/login/2fa/` |
| Template | `two_factor_verify.html` (desktop) or `mobile/verify.html` |
| Grant | Mid-login |

6-digit Google Authenticator code, or a one-time recovery code. Optional **Remember this computer** (trusted device, default 30 days via `STOCKFLOW_TRUSTED_DEVICE_DAYS`).

### Choose experience

| | |
| --- | --- |
| URL | `/choose/` |
| Template | `experience_choose.html` |
| Grant | Signed in |

**Mobile Experience** → `/app/`. **Desktop Experience** → `/`. Optional **Remember my choice**. Also in Company / Utility menus.

### My Security (2FA)

| | |
| --- | --- |
| URL | `/security/` |
| Template | `security_home.html` |
| Grant | Any signed-in user |

Toggle Google Authenticator. Owner (superuser) accounts cannot turn it off. Lists this user’s remembered computers (forget one) and this user’s sessions (sign out one, or all others). Links to setup / recovery codes.

### 2FA setup

| | |
| --- | --- |
| URL | `/security/2fa/setup/` |
| Template | `two_factor_setup.html` or `mobile/setup.html` |
| Grant | Signed in |

Scan QR in Google Authenticator, confirm with a 6-digit code. Then prints **10 recovery codes** (`recovery_codes.html` / `mobile/recovery.html`). Same recovery page regenerates codes from My Security (needs a live authenticator code).

### Signed-in devices

| | |
| --- | --- |
| URL | `/settings/devices/` |
| Template | `device_list.html` |
| Grant | `devices` (or Owner) |

Every browser session company-wide: user, device label, IP, signed-in, last activity, trusted flag. **Sign out** any session. **Sign out all other devices**. Lists remembered computers and each user’s 2FA status. Owner can reset another user’s 2FA from User Manager (`POST /settings/users/<pk>/reset-2fa/`).

---

## 2. Company

Menu **Company ▾**.

### Company Information

| | |
| --- | --- |
| URL | `/settings/company/` |
| Template | `company_settings.html` |
| Grant | `company` |

Printed on bills and slips: legal name, GSTIN, state code (CGST+SGST vs IGST), address (print block + e-invoice split lines / city / PIN), FY serial for bill numbers, salary period days (two halves of the month; `0` = last day), electricity/salary reminder days, low-stock threshold. Next bill number shown as hint. Print layouts live in Bill PDF Formats.

### Bill PDF Formats

| | |
| --- | --- |
| URL | `/settings/pdf-formats/` |
| Template | `bill_format_list.html` |
| Grant | `bill_formats` |

Master of A4 layouts. Columns: name, header/footer mm, margin, box count, bills using it, updated. **Design**, **Copy**, **Make default**, **Delete** (default cannot be deleted). New format from this page.

### Bill PDF designer

| | |
| --- | --- |
| URL | `/settings/pdf-formats/<id>/design/` |
| Template | `bill_format_designer.html` |
| Grant | `bill_formats` |

Live A4 preview. Add **text box** (move, resize, font, size, bold/italic/underline, align, colour, tokens like `{{company_name}}`, `Page {{page}} of {{pages}}`) or **photo** (move, resize, crop by pan/zoom). Drag band edges for header/footer height. Body fills the page and spills to a second sheet with header/footer repeated. Autosave to `/save/` and `/upload/`.

### User Manager

| | |
| --- | --- |
| URL | `/settings/users/` · `/settings/users/new/` · `/settings/users/<id>/edit/` |
| Template | `user_list.html`, `user_form.html` |
| Grant | `users` |

List of staff. Form: username, password, display name, active. Right pane ticks **features**, **reports**, and **notifications**. Search filters the grant list. Superusers stay full-access and skip ticks. Django `/admin/` redirects here.

### Factory Stock Control

| | |
| --- | --- |
| URL | `/reports/factory-stock/` |
| Template | `factory_stock.html` |
| Grant | `report.stock` |

Also under Reports → Stock and toolbar **ST**. KPI dashboard for material flow: on-hand, reserved, incoming, shortages, aging, low/over stock, recent movements. Filters and chips. Not a voucher — operations board.

---

## 3. Dashboard

| | |
| --- | --- |
| URL | `/` |
| Template | `dashboard.html` |
| Grant | `dashboard` |

Home after Desktop login.

**Stat cards:** production today (kg + units), dispatches gated today, stock value at sale rate, receivables, payables, last verified backup age (red after 36 h).

**Quick actions:** Book order, Dispatch slip, Bill, Receipt, Production entry. Links when pending gate slips or open bookings exist.

**Charts:** 12-month sales, 12-month purchases. Top-5 customers. Low-stock list (on-hand below company threshold). Raw-material average cost table. Recent activity feed.

---

## 4. Masters

Menu **Masters ▾**. Toolbar: **CU** Customer, **SU** Supplier, **PR** Product.

### Customer / Supplier list

| | |
| --- | --- |
| URL | `/parties/?type=customer` · `/parties/?type=supplier` |
| Template | `party_list.html` |
| Grant | `customers` or `suppliers` (ledger grant also opens list) |

Instant search grid: Name, Code, City, Phone, Balance. `/` focuses filter. F2 → new. Row opens the form. Type is customer or supplier; `both` parties appear in both lists.

### Customer / Supplier form

| | |
| --- | --- |
| URL | `/parties/new/?type=…` · `/parties/<id>/edit/` |
| Template | `party_form.html` |
| Grant | `customers` / `suppliers` |

INTAC-style window. Toolbar: New / Edit / Delete / Save / Print / View / Exit. Opening amount Dr/Cr on the bar.

**Fields:** name, 3 address lines, phone, fax, mobile, email, telex, credit days, interest %, immutable code (`CUST######` / `SUP######`), credit limit, Aadhar, CST, PAN, TIN, bank, transport, contact person, city, state, GSTIN, active. Delete blocked if ledger balance or ungated draft slips.

### Party ledger (from party)

| | |
| --- | --- |
| URL | `/parties/<id>/ledger/` |
| Template | `party_ledger.html` |
| Grant | Same as party |

Date, particular, LF, debit, credit, running Dr/Cr. Opening row. Date filter. Print.

### Party print

| | |
| --- | --- |
| URL | `/parties/<id>/print/` |
| Template | `party_print.html` |
| Grant | Same as party |

A4 master dump of the party.

### Product list

| | |
| --- | --- |
| URL | `/products/` |
| Template | `product_list.html` |
| Grant | `products` |

Grid with stock levels. Search. New product. Print list. Per-row Prices.

### Product form

| | |
| --- | --- |
| URL | `/products/new/` · `/products/<id>/edit/` |
| Template | `product_form.html` |
| Grant | `products` |

Tabs: description (code, name, category, unit, sale rate, GST%, HSN, active, customised-for-party) and **composition** BOM (raw material × qty per unit). Unit can be created inline. Customised SKUs: standard products plus that customer’s variants only show on that customer’s bill.

### Product price history

| | |
| --- | --- |
| URL | `/products/<id>/prices/` |
| Template | `product_price_history.html` |
| Grant | `products` |

Raw-material price book: purchase / market / opening rows. Date filter. Avg in filter, avg all, unit cost, BOM roll-up. Add market/opening rate (`POST …/prices/add/`). Purchase lines upsert their own row automatically.

### Product print list

| | |
| --- | --- |
| URL | `/products/print/` |
| Template | `product_print_list.html` |
| Grant | `products` |

Printable catalogue of SKUs + stock.

### Add unit

| | |
| --- | --- |
| URL | `/units/new/` |
| Template | `unit_form.html` |
| Grant | `units` |

Create a stock unit (NOS, KG, …). Also reachable from the product form.

### Product categories

| | |
| --- | --- |
| URL | `/categories/` · `/categories/new/` |
| Template | `category_list.html`, `category_form.html` |
| Grant | `categories` (new/sheet also needs `rate_sheets`) |

Name, code, goods type, product count, variables, formulas, active. Row → Rate Sheet. Delete category. Goods type set on the category (`…/goods-type/`).

### Rate sheet designer

| | |
| --- | --- |
| URL | `/categories/<id>/sheet/` |
| Template | `rate_sheet_designer.html` |
| Grant | `rate_sheets` |

Per-category formulas: variables (global / product / line scope) and expression rows. Drag reorder. Live eval. Save → `/sheet/save/`. Global variables appear on the Rate Card.

### Rate card

| | |
| --- | --- |
| URL | `/rate-card/` |
| Template | `rate_card.html` |
| Grant | `rate_card` |

Shared market inputs (copper, PVC, …). Change here; new bills pick up the new values. Old bills keep the snapshot they were saved with. Empty until a rate sheet defines a global variable.

### Banks

| | |
| --- | --- |
| URL | `/banks/` · `/banks/new/` · `/banks/<id>/` |
| Template | `bank_list.html`, `bank_form.html` |
| Grant | `banks` |

Bank accounts used on receipts/payments and printed on bills.

### Purchase Accounts (PUR A/c)

| | |
| --- | --- |
| URL | `/purchases/accounts/` |
| Template | `purchase_account_list.html` |
| Grant | `purchase_accounts` |

Purchase ledger names (PUR A/c) used on purchase vouchers.

### Purchase Other Charges

| | |
| --- | --- |
| URL | `/purchases/charges/` |
| Template | `purchase_charge_list.html` |
| Grant | `purchase_charges` |

Freight and other add/less heads. Also used as other-charges on sales bills.

---

## 5. Vouchers

Menu **Vouchers ▾**. Toolbar: **SA** Sales, **RC** Receipt, **PY** Payment.

### Sales voucher kinds (same form)

All use `/bills/new/?kind=…` then `bill_form.html` (except invoice/export first hit the choice screens). List at `/bills/` filtered by kind.

| Menu | Query | Inventory? |
| --- | --- | --- |
| Sales Invoice | `kind=invoice` | Yes — choice: fetch slip or blank |
| Service Charges Invoice | `kind=service&source=blank` | Amount-only |
| Credit Note | `kind=credit&source=blank` | Yes (returns) |
| Credit Note Without Inventory | `kind=credit_no_inv&source=blank` | Amount-only |
| Delivery Note | `/dispatch/new/` | Dispatch slip, not a bill |
| Export Invoice | `kind=export` | Same choice as invoice |
| Journal Debit Note | `kind=debit&source=blank` | Amount-only |

### Sales voucher — new choice

| | |
| --- | --- |
| URL | `/bills/new/` (invoice / export, no `source`) |
| Template | `bill_new_choice.html` |
| Grant | `bills` |

**Fetch from Dispatch slip** or **Make new bill**. Keys `1` / `2` / Esc. Service / credit / debit skip this — they do not create a slip.

### Fetch from Dispatch

| | |
| --- | --- |
| URL | `/bills/new/?source=dispatch` |
| Template | `bill_fetch_dispatch.html` |
| Grant | `bills` |

Unbilled, non-cancelled slips. Pick one → voucher with customer + qty/unit lines; edit rates then save. Bill ↔ slip is 1:1.

### Sales / Bill list

| | |
| --- | --- |
| URL | `/bills/` |
| Template | `bill_list.html` |
| Grant | `bills` |

Invoice no, type, internal uid, date, party, from-slip, taxable, GST, total. Print. F2 new. Link to PDF formats.

### Sales voucher form

| | |
| --- | --- |
| URL | `/bills/new/?source=blank` · `/bills/<id>/` |
| Template | `bill_form.html` |
| Grant | `bills` |

Toolbar New / Modify / Delete / Save / Details / Print.

**Head:** customer (Lookup — products disabled until chosen), date, bill no (FY serial, editable), salesman, PDF format.

**Line strip:** product (standard + that customer’s customised), qty, unit, rate, Dis%, net rate. Optional rate build-up (`1.814 * 410 = 743.74`). Last-billed rate defaults per customer/product. Unit cost / margin hint (warns on loss, does not block). GST% on the grid. Edit pencil reloads a line into the strip.

**Other charges** box. Live totals: taxable, CGST+SGST or IGST (party state vs company state), round-off, amount in words (crore/lakh).

**Details overlay:** consignee, G/R no, transporter, banker, weight, bags, CD %.

Blank-bill path creates a stub dispatch slip so `Bill.dispatch` is always set. Print → `/bills/<id>/print/`.

### Purchase voucher kinds (same form)

`/purchases/new/?kind=…` → `purchase_form.html`. List `/purchases/`.

| Menu | Query | Shortcut |
| --- | --- | --- |
| Purchase Invoice | `kind=invoice` | Ctrl+P |
| Service Charges Purchase | `kind=service` | |
| Debit Note | `kind=debit` | Ctrl+K |
| Debit Note Without Inventory | `kind=debit_no_inv` | |
| Purchase Challan | `kind=challan` | Ctrl+H |
| Journal Credit Note | `kind=journal_credit` | |

### Purchase list

| | |
| --- | --- |
| URL | `/purchases/` |
| Template | `purchase_list.html` |
| Grant | `purchases` |

Supplier voucher grid. New, print, search.

### Purchase form

| | |
| --- | --- |
| URL | `/purchases/new/` · `/purchases/<id>/` |
| Template | `purchase_form.html` |
| Grant | `purchases` |

Supplier, date, supplier bill no, PUR A/c, category. Product lines: qty × rate, GST%. Charge lines (freight etc.). Inventory kinds post raw stock + supplier ledger + expense sync. Service / debit-without-inventory / journal credit are amount-only. Print → `/purchases/<id>/print/`.

### Receipt / Payment list

| | |
| --- | --- |
| URL | `/vouchers/receipt/` · `/vouchers/payment/` |
| Template | `voucher_list.html` |
| Grant | `receipts` / `payments` |

Series `RCTyymm####` / `PMTyymm####`. Search. New.

### Receipt / Payment form

| | |
| --- | --- |
| URL | `/vouchers/<vtype>/new/` · `/vouchers/<vtype>/<id>/` |
| Template | `receipt_form.html` (and `voucher_form.html` for the shared chrome) |
| Grant | `receipts` / `payments` |

Date, party (Lookup), amount, mode Cash / CHQ NO. / UPI / NEFT, reference, “against bill nos.”, bill-adjust grid (`GET /api/receipt/bills/<party_id>/`), note. Posts to party ledger. Print → `/vouchers/<vtype>/<id>/print/`.

---

## 6. Transactions

Menu **Transactions ▾**. Toolbar: **PU** Purchase, **CH** Challan, **BK** Book, **EN** Entry.

### Dispatch list

| | |
| --- | --- |
| URL | `/dispatch/` |
| Template | `dispatch_list.html` |
| Grant | `dispatch` |

Day-to-day challans. Slip, date, party, vehicle, billed/unbilled, publish status. Edit, print, create bill. Link to Dispatch Report for history filters.

### Dispatch entry

| | |
| --- | --- |
| URL | `/dispatch/new/` · `/dispatch/<id>/edit/` |
| Template | `dispatch_form.html` |
| Grant | `dispatch` |

Party, transport, vehicle (validated Indian format), product lines. Series `DSyymm####`. Unique QR on print. Slip ≠ bill. Cancel → confirm page.

### Dispatch detail

| | |
| --- | --- |
| URL | `/dispatch/<id>/` |
| Template | `dispatch_detail.html` |
| Grant | `dispatch` or `report.dispatch` |

Read-only slip: lines, gate status, billing. Create bill if unbilled.

### Dispatch cancel confirm

| | |
| --- | --- |
| URL | `/dispatch/<id>/cancel/` |
| Template | `dispatch_cancel_confirm.html` |
| Grant | `dispatch` |

Confirm cancel. Blocked if already gated/billed as rules require.

### Booking list

| | |
| --- | --- |
| URL | `/booking/` |
| Template | `booking_list.html` |
| Grant | `bookings` |

Sale holds `BKyymm####` and purchase commitments `POyymm####`. Status, party, qty. Confirm, cancel, convert to dispatch, print.

### Book order

| | |
| --- | --- |
| URL | `/booking/new/` |
| Template | `booking_form.html` |
| Grant | `bookings` |

Kind: customer (BK) or supplier (PO). Party + product lines. Rate defaults to unit cost / rate engine / sale rate. **Save & reserve** via `POST /api/booking/`. Available = on-hand − reserved. Draft holds nothing. Shortage does not block save; reserve refuses over-available (409). Confirm commits. Convert copies lines to a dispatch; hold drops at gate.

### Booking detail

| | |
| --- | --- |
| URL | `/booking/<id>/` |
| Template | `booking_detail.html` |
| Grant | `bookings` |

Lines, reserved qty, linked slip. Confirm / cancel / dispatch / print.

### Booking cancel confirm

| | |
| --- | --- |
| URL | `/booking/<id>/cancel/` |
| Template | `booking_cancel_confirm.html` |
| Grant | `bookings` |

Releases the hold. Unlinks an ungated slip.

### Material board

| | |
| --- | --- |
| URL | `/materials/` |
| Template | `material_dashboard.html` |
| Grant | `bookings` |

Pick a product. Shows on-hand, reserved (sale + manufacturing), available, incoming, required to manufacture, projected shortage, avg cost, purchase history, linked bookings.

### Production list

| | |
| --- | --- |
| URL | `/production/` |
| Template | `production_list.html` |
| Grant | `production` |

Batches. New entry, print.

### Production entry

| | |
| --- | --- |
| URL | `/production/new/` · `/production/<id>/` |
| Template | `production_form.html` |
| Grant | `production` |

Open as **weighing machine** (scale PRINT API, default 10 units/PRINT) or **manual** (typed units + kg). Scale PRINTs stream into an open batch (`POST /api/scale/print/`). Extra manual remainder lines tagged `manual`. BOM raw materials deduct. Product profile JSON at `/production/profile/<product_id>/`. Print → `/production/<id>/print/`.

---

## 7. Expenses & payroll

Menu **Expenses ▾**. Toolbar **EP**. Shared sub-nav `_expense_nav.html`.

### Expense dashboard

| | |
| --- | --- |
| URL | `/expenses/` |
| Template | `expense_dashboard.html` |
| Grant | `expenses` or `report.expenses` |

Month / today / year totals. Pending and overdue. Category cards: raw material, freight, electricity, salary, dihadi, commission, other. Click a figure → ledger. Trend charts. Quick-add buttons.

### Expense ledger

| | |
| --- | --- |
| URL | `/expenses/ledger/` |
| Template | `expense_ledger.html` |
| Grant | `expenses` or `report.expenses` |

Unified reporting rows by source + category. Filter date, status, category. Purchase freight/material sync automatically — do not re-enter.

### Expense report

| | |
| --- | --- |
| URL | `/expenses/report/` |
| Template | `expense_ledger.html` (same view as ledger) |
| Grant | `expenses` or `report.expenses` |

Alias of the expense ledger — same filters, printable dump.

### Category summary

| | |
| --- | --- |
| URL | `/expenses/summary/` |
| Template | `expense_category_summary.html` |
| Grant | `expenses` or `report.expenses` |

Totals by category for the period.

### Electricity bills

| | |
| --- | --- |
| URL | `/expenses/electricity/` · `/expenses/electricity/new/` · `/<id>/` |
| Template | `electricity_list.html`, `electricity_form.html` |
| Grant | `electricity` |

Bill list, due date. Pay / cancel (never delete). Due / overdue notifications.

### Employees

| | |
| --- | --- |
| URL | `/expenses/employees/` · `/new/` · `/<id>/` |
| Template | `employee_list.html`, `employee_form.html` |
| Grant | `employees` |

Permanent / temporary / dihadi. Leave = status Left — never delete.

### Salary dashboard

| | |
| --- | --- |
| URL | `/expenses/salary/` |
| Template | `salary_dashboard.html` |
| Grant | `employees` |

Due today, this week, pending, overdue, paid this month, salary vs dihadi expense, active / recently left. Generate period salaries. Excel export. Enter salary / dihadi.

### Salary entries

| | |
| --- | --- |
| URL | `/expenses/salary/entries/` · `/new/` · `/<id>/` |
| Template | `salary_list.html`, `salary_form.html` |
| Grant | `employees` |

Twice-monthly periods (company start/end/due days). Series `SAL…`. Pay / cancel. Preview calc is JSON (`/expenses/salary/preview/`), not a page. Excel at `/expenses/salary/excel/`.

### Dihadi

| | |
| --- | --- |
| URL | `/expenses/dihadi/` · `/new/` · `/<id>/` |
| Template | Same `salary_list.html` / `salary_form.html` with wage title |
| Grant | `employees` |

Daily wage: days × rate + overtime. Series `WAG…`.

### Sales persons

| | |
| --- | --- |
| URL | `/expenses/sales-persons/` · `/new/` · `/<id>/` |
| Template | `salesperson_list.html`, `salesperson_form.html` |
| Grant | `sales_persons` |

Area, mobile, commission type (% / fixed / per unit).

### Commission

| | |
| --- | --- |
| URL | `/expenses/commission/` · `/new/` · `/<id>/` |
| Template | `commission_list.html`, `commission_form.html` |
| Grant | `sales_persons` |

Entries optionally linked to bills. Pay / cancel.

### Other expenses

| | |
| --- | --- |
| URL | `/expenses/other/` · `/new/` · `/<id>/` |
| Template | `other_expense_list.html`, `other_expense_form.html` |
| Grant | `expenses` |

Category/subcategory, optional payee party, attachment. Cancel (never delete).

---

## 8. Reports

Menu **Reports ▾**. Most accept date range; print and CSV where the page shows those buttons. Account picker on customer/supplier reports is the same Lookup as bills.

### Customer reports

Grant: `report.customer_ledger` or `customers`.

| Screen | URL | Template | What |
| --- | --- | --- | --- |
| Customer Ledger | `/reports/customer-ledger/` | `report_customer_ledger.html` | One account, running Dr/Cr |
| Receivable Statement | `/reports/receivable-statement/` | `report_receivable_statement.html` | Open invoices by party |
| Receivable Summary | `/reports/receivable-summary/` | `report_receivable_summary.html` | Totals per party |
| Age Analysis | `/reports/age-analysis/` | `report_age_analysis.html` | Buckets by credit age |
| Invoice Wise Outstanding | `/reports/invoice-outstanding/` | `report_invoice_outstanding.html` | Per bill still due |
| Customer’s Grading | `/reports/customer-grading/` | `report_customer_grading.html` | Rank / grade by activity |
| All Customer Outstanding (Days) | `/reports/customer-outstanding-days/` | `report_customer_outstanding_days.html` | Days overdue for every customer |

### Supplier reports

Grant: `report.supplier_ledger` or `suppliers`. Same templates as customer, titled payable / supplier.

| Screen | URL |
| --- | --- |
| Supplier Ledger | `/reports/supplier-ledger/` |
| Payable Statement | `/reports/payable-statement/` |
| Payable Summary | `/reports/payable-summary/` |
| Age Analysis | `/reports/supplier-age-analysis/` |
| Invoice Wise Outstanding | `/reports/supplier-invoice-outstanding/` |
| All Supplier Outstanding (Days) | `/reports/supplier-outstanding-days/` |

### Sales analysis

Grant: `report.sales`. Sub-nav `_sales_analysis_nav.html`. Daily or monthly grouping, party / salesman / search filters. CSV on book views.

| Screen | URL | Template | What |
| --- | --- | --- | --- |
| Sales Book | `/reports/sales/` | `report_sales_book.html` | Invoice book (qty, tax, others, bill amount) |
| Invoice Register | `/reports/sales/invoice-register/` | same | Same book, register title |
| Product Wise | `/reports/sales/product/` | `report_sales_product.html` | Ctrl+F1. Category / goods type / summary |
| Party Wise | `/reports/sales/party/` | `report_sales_party.html` | Totals by customer |
| Party & Product Wise | `/reports/sales/party-product/` | `report_sales_party_product.html` | Item × party |
| Forms Due Statement | `/reports/sales/forms-due/` | `report_sales_forms_due.html` | Pending statutory forms |
| Credit Book | `/reports/sales/credit-book/` | `report_sales_book.html` | Credit notes |
| Sales Man Commission | `/reports/sales/commission/` | `report_salesman_commission.html` | Commission vs bills |
| Journal Debit Book | `/reports/sales/journal-debit/` | `report_sales_book.html` | Journal debit notes |

### Purchase analysis

Grant: `report.purchase`. Sub-nav `_purchase_analysis_nav.html`.

| Screen | URL | Template | What |
| --- | --- | --- | --- |
| Purchase Book | `/reports/purchase/` | `report_purchase_book.html` | Purchase voucher book |
| Purchase Register | `/reports/purchase/register/` | `report_purchase_register.html` | Register layout |
| Product Wise | `/reports/purchase/product/` | `report_purchase_product.html` | Ctrl+F2 |
| Vendor Wise | `/reports/purchase/party/` | `report_purchase_party.html` | Totals by supplier |
| Party & Product Wise | `/reports/purchase/party-product/` | `report_purchase_party_product.html` | Item × vendor |
| ST-2 Register | `/reports/purchase/st2/` | `report_purchase_st2.html` | ST-2 |
| ST-2 Summary | `/reports/purchase/st2/?rtype=summary` | same | Summary mode |
| Debit Book | `/reports/purchase/debit-book/` | `report_purchase_book.html` | Debit notes |
| Journal Credit Book | `/reports/purchase/journal-credit/` | `report_purchase_book.html` | Journal credits |

### Stock reports

| Screen | URL | Template | Grant | What |
| --- | --- | --- | --- | --- |
| Factory Stock Control | `/reports/factory-stock/` | `factory_stock.html` | `report.stock` | See [Company](#2-company) |
| Stock Ledger | `/reports/stock-ledger/` | `report_stock_ledger.html` | `report.stock_ledger` | Product filter. In/out + running |
| Stock Summary | `/reports/stock-summary/` | `report_stock_summary.html` | `report.stock` | Closing by SKU |
| Stock on Hand | `/reports/stock/` | `report_stock.html` | `report.stock` | Machine vs manual split; negatives highlighted |
| Stock Day Book | `/reports/stock-day-book/` | `report_stock_day_book.html` | `report.stock` | Movements that day; party filter |
| Value Analysis | `/reports/stock-value/` | `report_stock_value.html` | `report.stock` | Qty × rate |
| Under Stock | `/reports/stock-under/` | `report_stock_under.html` | `report.stock` | Below company threshold |
| Over Stock | `/reports/stock-over/` | `report_stock_over.html` | `report.stock` | Above threshold |
| Negative Stock | `/reports/negative-stock/` | `report_negative_stock.html` | `report.negative_stock` | Overdrawn SKUs |
| Aging Report | `/reports/stock-aging/` | `report_stock_aging.html` | `report.stock` | Age buckets |

### Other reports

| Screen | URL | Template | Grant | What |
| --- | --- | --- | --- | --- |
| Production Loss | `/reports/loss/` | `report_loss.html` | `report.loss` | BOM expected vs actual, yield % |
| Cost & Margin | `/reports/cost-margin/` | `report_cost_margin.html` | `report.cost_margin` | Sale rate vs weighted avg / BOM unit cost |
| Booking Ledger | `/reports/booking-ledger/` | `report_booking_ledger.html` | `bookings` | Movement / standing of bookings |
| Booking Profit / Loss | `/reports/booking-pnl/` | `report_booking_pnl.html` | `report.booking_pnl` | Booked rate vs billed |
| Dispatch Report | `/reports/dispatch/` | `report_dispatch.html` | `report.dispatch` or `dispatch` | Date, publish, billed/unbilled. Create bill from row |
| Pending Gate Slips | `/reports/pending-slips/` | `report_pending_slips.html` | `report.pending_slips` | Published slips not yet scanned |
| GST Summary | `/reports/gst/` | `report_gst.html` | `report.gst` | Taxable + tax by rate |
| Expense Report | `/expenses/report/` | `expense_ledger.html` | `report.expenses` | Same page as Expense Ledger |
| Backup Health | `/reports/backups/` | `report_backups.html` | `report.backups` | Every BackupRun; last verified age; red after 36 h |

---

## 9. Utility

Menu **Utility ▾**. Toolbar **GT** Gate.

### Gate scan

| | |
| --- | --- |
| URL | `/gate/` |
| Template | `gate_scan.html` |
| Grant | `gate` |

Full-screen for the gate phone (browser, not a native app). 1) Scan QR or type slip no → lookup (`GET /api/gate/lookup/`) shows party, vehicle, lines. 2) **Mark material dispatched** → `POST /api/gate/scan/` reduces stock once (idempotent). Giant green OK or red error.

### Bulk e-invoice JSON

| | |
| --- | --- |
| URL | `/utility/einvoice-json/` |
| Template | `einvoice_bulk_json.html` |
| Grant | `einvoice` |

Date range. Bills without IRN. Pre-flight ready vs blocked (reasons). Download NIC INV-01 ZIP for GST portal bulk upload. Live GSTZen IRN not wired — see [EINVOICE_PLAN.md](EINVOICE_PLAN.md).

Company Settings, Bill PDF Formats, User Manager, My Security, Mobile or Desktop, Signed-in Devices also appear here (same pages as Company).

---

## 10. Notifications

| | |
| --- | --- |
| URL | `/notifications/` |
| Template | `notification_list.html` |
| Grant | Signed in (kinds filtered by notification grants) |

Titlebar bell → dropdown (production, dispatch/gate, backup, low stock, electricity, salary, unread only) then this feed. Filter by type / unread. Mark one read or all. Events also push to ntfy when `STOCKFLOW_NTFY_URL` is set.

---

## 11. Print sheets

A4 layouts, same grant as the source voucher. Print regenerates; PDFs are not stored.

| Screen | URL | Template |
| --- | --- | --- |
| Party | `/parties/<id>/print/` | `party_print.html` |
| Products | `/products/print/` | `product_print_list.html` |
| Receipt / Payment | `/vouchers/<vtype>/<id>/print/` | `voucher_print.html` |
| Purchase | `/purchases/<id>/print/` | `purchase_print.html` |
| Production | `/production/<id>/print/` | `production_print.html` |
| Dispatch slip (QR) | `/dispatch/<id>/print/` | `print_docs.html` |
| Booking | `/booking/<id>/print/` | `booking_print.html` |
| Bill / credit / export | `/bills/<id>/print/` | `bill_print.html` + `_bill_body.html` |

---

## 12. Mobile app

PWA at `/app/` (`mobile/app.html` + `app.js`). Installable (`manifest.json`, `sw.js`). Bottom tabs depend on grants. Stock writes **only** through `/api/gate/scan/`.

Auth skins: `mobile/login.html`, `mobile/verify.html`, `mobile/setup.html`, `mobile/recovery.html`.

| Hash | Screen | What |
| --- | --- | --- |
| `#/` | Home | Greeting, KPIs, today’s slips, low stock, quick actions |
| `#/scan` | SCAN | Camera QR (jsQR) → lookup then confirm gate |
| `#/analytics` | Analytics | Charts (range) |
| `#/reports` · `#/reports/<kind>` | Reports | Card list then a report; `?range=today` etc. |
| `#/stock` | Stock | On-hand list |
| `#/stock/<id>` | Stock detail | One SKU |
| `#/dispatches` | Today’s dispatches | List |
| `#/dispatch/<id>` | Dispatch detail | Slip + lines |
| `#/party/<id>` | Party | Party snapshot |
| `#/search` | Search | Products, parties, bills, purchases — [MOBILE_SEARCH.md](MOBILE_SEARCH.md) |
| `#/notifications` | Notifications | Same events as desktop bell |
| `#/settings/notifications` | Notification settings | In-app toggles per kind |
| `#/more` | More | Search, stock, dispatches, notifications, desktop experience, sign out |

---

## Shared chrome (every desktop page)

| Piece | Where |
| --- | --- |
| Black titlebar | Brand → dashboard. Company name → settings. Bell. User. |
| Menubar | Company · Masters · Vouchers · Transactions · Expenses · Reports · Utility |
| Toolbar | CU SU PR PU SA RC PY CH BK EN ST EP RP GT EX |
| Page title | `.page-title` from `{% block topbar_title %}` |
| Lookup overlay | Customer, supplier, product, account, bank — [SEARCH_MENU.md](SEARCH_MENU.md) |
| Mobile search | `/app/` list bars + party/product sheet — [MOBILE_SEARCH.md](MOBILE_SEARCH.md) |
| Flash messages | Django messages under the title |

Django `/admin/` is not a screen — it 302s to User Manager.
