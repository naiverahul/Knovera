# First-login tutorial

**Status:** planning only. Do not build until this file is accepted.

**Where it runs:** the server the user is already logged into. Dev (`ytna_dev`) and prod (`stockflow`) follow the same rule.

**Binding rule:** nothing typed or clicked in a tutorial is stored. Not in Postgres, not in Redis, not in media, not in a new table, not in `django_session`, not in an audit log. Exit, finish, or close the tab and the practice set is gone.

Save on the dev database, `is_practice` rows, and “save then roll back” are all rejected. A rolled-back save still burns the next bill or voucher number, because Postgres sequences do not roll back. The tutorial never calls `Model.save()` or `delete()`. Print and Delete do not open print or delete URLs.

Login, 2FA, and the existing session cookie stay as they are. The tutorial must not add keys to `request.session`.

---

## How to open it

### First login

After 2FA and the Mobile or Desktop choice, the dashboard shows a card. Two buttons, both large:

| Button | What it does |
|---|---|
| **Start tutorial** | Sets cookie `knovera_tutorial=1`. Opens Phase 1 (Customer). One feature at a time, in the order below. |
| **Exit** | Leaves the tutorial. Stays logged in on the dashboard. Does not set the cookie. Does not log out. |

Exit is not Company → Exit / Logout, and not the voucher Esc button. Those sign out or leave a form. This Exit only dismisses the course.

The card is not stored as “user declined”. A new tab can show it again. This tab remembers `knoveraTutorialDone` in `sessionStorage` only after Finish or Exit, so the card does not repeat in the same tab.

### Company menu

Add **Tutorial** at the top of the Company dropdown, above Company Information. No access-key gate. Every signed-in user sees it.

```
Company ▾
  Tutorial
  ——————————
  Company Information
  …
  Exit / Logout
```

**Tutorial** opens a picker. Each row is one feature. Pick a row and only that feature’s tutorial runs. Finish returns to the picker. The picker does not start the next feature by itself.

While a feature tutorial is open, the coach bar has the same **Exit** button as first login: stop, clear the practice list and the cookie, return to the dashboard, stay logged in.

---

## Practice save (every phase that asks for an entry)

1. Coach highlights one control and says what it does.
2. The form is the real screen. Sample values are filled in the browser.
3. The form’s `action` is removed while the cookie is set. Submit stays in the page script.
4. The script checks the fields for that feature. Blank or wrong fields stay on the step.
5. On pass, the script stores a practice object in `sessionStorage` key `knoveraTutorial` and shows “Practice save — nothing stored”.
6. A later feature reads that list when it must name “the invoice you just made”. It does not query Bill or Purchase.

`sessionStorage` never goes to the server. Finish and Exit delete the key.

**Server lock.** While `knovera_tutorial=1`:

- Middleware rejects POST, PUT, PATCH, and DELETE on master, voucher, dispatch, booking, production, expense, and empty-return routes with HTTP 409 and “Tutorial practice is not saved.”
- GET stays open.
- The cookie is set from the browser. The server only reads it. No row, no log, no session key.
- Each save view (`bill_form`, `purchase_form`, `voucher_form`, `dispatch_form`, `production_form`, `booking_form`, party / product / bank forms, expense pay/cancel, empty-return form) returns before `form.save()` or `delete()` if the cookie is set.

Cookie absent: normal saves work.

A phase is skipped in the Start-all path when the user has no access key for that screen. The picker hides that row. No fake permission.

---

## Shared buttons

These sit on masters and vouchers. Each feature tutorial names the ones that screen actually has.

| Button | Key | Meaning | During tutorial |
|---|---|---|---|
| New | F2 | Blank document of this kind | Clears the practice form in the tab |
| Modify | F3 | Open a saved document, or the list | Opens the practice copy in the tab. No database row |
| Delete | F4 | Remove this document | Drops it from the tab list. No delete POST |
| Save | F5 | Post the document | Browser check only. No POST |
| Print / Save+Print | F6 | Print | Preview built in the tab. No print URL |
| Exit | Esc | Leave the form | Back to that feature’s list. Does not end the course |
| Sale Details / Purchase Details | — | GR, order, transport, due date | Panel opens. Values stay in the tab |
| Customer / Supplier Profile | — | Party master | Practice party from the tab, not `party-edit` |

Receipt and payment also use F7 for the slip preview. Same rule: tab only.

Practice names used when a phase needs them. They are labels in the tab, not rows.

| Role | Name | Figures |
|---|---|---|
| Customer | Tutorial Customer | State 27 |
| Supplier | Tutorial Supplier | |
| Finished good | Tutorial FG | Sales 10 × 100 = 1,000 |
| Raw material | Tutorial RM | Purchase 25 × 80 = 2,000 |
| Bank | Tutorial Bank | Named on the bank receipt step. The required receipt save stays cash |
| Practice doc nos. | `TUT-P-1`, `TUT-S-1` | Assigned in the tab when those phases pass. Not `bill_no` from Postgres |

---

## Feature catalog

Every menu feature is listed here. The phase column is the hands-on tutorial. “Picker only” means the catalog explains it and the Company → Tutorial row is a short look, with no sample save.

### Company

| Feature | What it does | Buttons | Phase |
|---|---|---|---|
| Tutorial | Opens the one-feature picker | Start that feature, Exit | This menu item. Not a data entry |
| Company Information | Legal name, GSTIN, address, FY, logo | Save on that screen | Picker only. Do not practice-save company settings |
| Bill PDF Formats | Invoice print layout | Design, upload, set default | Picker only |
| User Manager | Staff logins and access keys | New, Edit, Delete | Picker only |
| My Security (2FA) | Authenticator and recovery codes | Setup, disable, regenerate | Picker only |
| Mobile or Desktop | Chooses `/app/` or the desktop ERP | Mobile, Desktop, remember | Picker only |
| Signed-in Devices | Browsers that stayed trusted | Forget | Picker only |
| Dashboard | Home totals after login | Links into lists | Phase 0 is the welcome card, not a dashboard edit |
| Factory Stock Control | On-hand by product | Drill into a product | Picker only. Read |
| Exit / Logout | Ends the session | One button | Point at it in the welcome card. Do not press it during the course |

### Masters

| Feature | What it does | Entry fields | Buttons | Phase |
|---|---|---|---|---|
| Customer | Party who buys. Sales, receipt, dispatch, and booking use this | Name, address, state, GSTIN, phone | New F2, Edit, Delete F4, Save F5, Print F6, Exit Esc | 1 |
| Supplier | Party who sells to the mill. Purchase and payment use this | Same shape as customer, supplier flag | Same bar | 2 |
| Product | SKU on bill, purchase, production, booking lines | Name, code, unit, HSN, GST % | New, Edit, Delete, Save, Prices, Exit | 3 |
| Packing material | Reel, drum, coil types tracked out with dispatch and back on empty return | Code, name | List, New, Edit, Delete | 4 |
| Add Unit | Unit label (KG, COIL, …) used on lines | Name | Save | Picker only. Tutorial FG uses KG already on the form |
| Purchase Other Charges | Freight, loading, and similar add-on accounts | Name, add/less | List, New | Picker only |
| Purchase Accounts (PUR A/c) | Purchase head and default GST % copied onto the purchase voucher | Name, GST % | List, New | Named inside Phase 5. No separate save |
| Bank | Cash-at-bank account for receipt and payment | Name, code, bank, branch, account no, IFSC, type, holder | New, Modify, Delete, Save, Exit | 6 |

Toolbar under the menu repeats Customer, Supplier, Product. The coach names the toolbar icon once in Phase 1.

### Sales vouchers (Vouchers → Sales Voucher)

All of these open the sales form (`bill-new`) except Delivery Note, which is the dispatch slip.

| Voucher | Route | What a real save does | Fields the user fills | Extra buttons | Phase |
|---|---|---|---|---|---|
| Sales Invoice | `bill-new` | Stock out, customer debit, GST invoice | Customer, Sales A/c, Inv # / Date, PDF format, product, qty, unit, rate, disc, HSN, GST % | Sale Details, Cash Sales, Customer Profile, Save+Print | 7 |
| Service Charges Invoice | `?kind=service&source=blank` | Amount only. No stock | Customer, amount, narration / charge line | Same bar. No product qty | 8 |
| Credit Note | `?kind=credit&source=blank` | Stock back in, reduces the invoice | Customer, Against the sales invoice, product, qty | Against, Sale Details | 9 |
| Credit Note Without Inventory | `?kind=credit_no_inv&source=blank` | Amount only. No stock | Customer, amount | Against optional | 10 |
| Delivery Note | `dispatch-new` | Slip. Stock leaves at gate scan, not on save. Not a tax invoice | Customer, vehicle no, product, qty, packing type | Make Bill on the detail screen (look only) | 11 |
| Export Invoice | `?kind=export` | Sales invoice with export supply type (EXPWP / EXPWOP / DEXP) | Customer, Supply, product, qty, rate | Supply dropdown, Sale Details | 12 |
| Journal Debit Note | `?kind=debit&source=blank` | Customer debit. No stock | Customer, amount | No product grid | 13 |

Sale Details panel (invoices that have it): G.R # / date, order # / date, challan # / date, transport, sales man, commission, shipped-to. The tutorial opens it once on the sales invoice and does not require every box.

Line amount on screen is qty × rate minus disc. Display only.

### Purchase vouchers (Vouchers → Purchase Voucher)

| Voucher | Route | What a real save does | Fields the user fills | Extra buttons | Phase |
|---|---|---|---|---|---|
| Purchase Invoice | `purchase-new?kind=invoice` (Ctrl+P) | Stock in, supplier credit | Supplier, PUR A/c, GST %, supplier invoice #, date, product, packing material, qty, weight kg, rate, disc | Purchase Details, Cash Purchase, Orders, Challans, Supplier Profile, Save+Print | 5 |
| Service Charges Purchase | `?kind=service` | Amount only. No stock | Supplier, amount | No product line | 14 |
| Debit Note | `?kind=debit` (Ctrl+K) | Stock out, reduces the purchase | Supplier, Against purchase, product, qty | Against | 15 |
| Debit Note Without Inventory | `?kind=debit_no_inv` | Amount only. No stock | Supplier, amount | Against optional | 16 |
| Purchase Challan | `?kind=challan` (Ctrl+H) | Document only. No payable, no stock | Supplier, product, qty, Print Challan with Rate | Purchase Details | 17 |
| Journal Credit Note | `?kind=journal_credit` | Supplier credit. No stock | Supplier, amount | No product line | 18 |

Purchase Details panel: G.R #, order, challan, transport, banker, salesman, due date, description, commission. Opened once on the purchase invoice.

### Receipt and payment

| Voucher | Route | What a real save does | Fields | Buttons | Phase |
|---|---|---|---|---|---|
| Receipt | `voucher-new` receipt | Money in. Reduces customer due when Adjust is filled. Adjust 0 = on account | Cash or Bank, bank account, date, account (customer), cheque no, amount, narration, Against bills (bill no, due, adjust) | New, Modify, Delete, Save, Print (F6 voucher, F7 slip), Exit, + Add line, + bank | 19 |
| Payment | `voucher-new` payment | Money out. Reduces supplier due when Adjust is filled | Same shape, supplier account | Same bar | 20 |

### Transactions

| Feature | What it does | Fields | Buttons | Phase |
|---|---|---|---|---|
| Purchase list | History of purchase vouchers | Date filter | Open, New | Covered by Phase 5 Exit back to the list |
| Sales / Bill list | History of sales vouchers | Date filter, kind | Open, New | Covered by Phase 7 |
| Challan / Dispatch report | List of slips | Filters | Open, print | Picker only. Read |
| Production (Entry) | Finished goods into stock. One document, many lines | Date, remarks, product, qty | New, Modify, Save, Print, Exit | 21 |
| Dispatch slip | Same document as Delivery Note | See Delivery Note | New Dispatch Slip | Phase 11 |
| Empty packing return | Customer sends reels or drums back | Customer, packing type, qty, date | New, Save, Print, Exit | 22 |
| Empty returns list | History of those returns | | Open | Covered by Phase 22 |
| Book Order | Reserves qty for a customer or a supplier order | Kind (customer/supplier), party, notes, date, delivery/required, product, qty, rate, optional processing cost | New, Modify, Delete, Save, Save+Print, Exit | 23 |
| Bookings list | History | | Open, confirm, cancel, dispatch | Confirm, cancel, and dispatch are named in Phase 23 and not pressed |
| Booking Report | Party wise, product wise, age | Filters | | Picker only |
| Material | Material balances tied to bookings | | | Picker only |

### Expenses

| Feature | What it does | Sample entry | Phase |
|---|---|---|---|
| Expense dashboard | Totals | None | Picker only |
| Expense ledger | Lines by date | None | Picker only |
| Electricity | Bill in, then Pay or Cancel | Look. Do not press Pay or Cancel | Picker only |
| Employees | Staff master | Look | Picker only |
| Salary | Monthly pay. Pay posts cash out | Look. Do not press Pay | Picker only |
| Dihadi | Daily wage entry, same salary form | Look | Picker only |
| Sales Persons | Commission agents | Look | Picker only |
| Commission | Commission bill. Pay posts cash out | Look. Do not press Pay | Picker only |
| Other Expenses | One-off expense | Amount 100, narration “Tutorial expense” | 24 |
| Expense Report / Category Summary | Read | None | Picker only |

### Reports

Read-only. Opening one does not insert a row. Phase 25 is the only report tutorial, and it exists to show the practice names are absent.

| Group | Screens |
|---|---|
| Customer | Ledger, receivable statement, receivable summary, age analysis, weekly analysis, invoice-wise outstanding, grading, outstanding days, detailed |
| Supplier | Ledger, payable statement, payable summary, age, weekly, invoice-wise outstanding, outstanding days, detailed |
| Sales analysis | Sales book, invoice register, product wise (Ctrl+F1), party wise, party & product, forms due, credit book, salesman commission, journal debit book |
| Purchase analysis | Purchase book, register, product wise (Ctrl+F2), vendor wise, party-product, ST-2 register, ST-2 summary, debit book, journal credit book |
| Stock | Factory stock, stock ledger, summary, on hand, packing with customers, packing material ledger, day book, value, under stock, over stock, negative, aging |
| Other | Production loss, cost & margin, booking party/product/age, booking profit/loss, dispatch, pending gate slips, GST summary, expense report, backup health, AI usage |

### Utility and toolbar

| Feature | What it does | Phase |
|---|---|---|
| Gate Scan | Scan a dispatch out of the gate. This is the stock-out for a delivery note | Picker only. Do not scan |
| Chat | Questions against live books | Picker only |
| AI usage | Token totals | Picker only |
| Toolbar | Customer, Supplier, Product, Purchase, Sales, Receipt, Payment, Challan, Book, Entry, Stock, Expense, Report, Gate, Chat, Exit | Named in the feature whose screen it opens. Toolbar Exit is Logout — the coach says so and does not press it |

---

## Phases

Each phase is one feature. Start tutorial runs them in this order. Company → Tutorial runs whichever row is picked, alone.

Practice save steps use the sample figures above. Buttons are explained in this order on that screen: New, Modify, Delete, Save, Print, the extra buttons that screen has, then Esc. Then the user fills the sample and presses Save.

### Phase 0 — Welcome (first login only)

Not a voucher.

- Card on the dashboard.
- **Start tutorial** → Phase 1.
- **Exit** → dashboard, cookie off, stay logged in.
- One line points at Company → Tutorial for later, and at Company → Exit / Logout so they do not confuse it with Exit on this card.

### Phase 1 — Customer

Open Masters → Customer, or the Customer toolbar button.

Coach: list is everyone who buys. New (F2) opens a blank customer. Edit changes one. Delete (F4) removes one who has no bills. Save (F5) would write the master. Print (F6) prints the card. Esc returns to the list.

User enters name **Tutorial Customer**, state **27**, and practice-saves.

Pass: tab list contains that customer. No `Party` row is created.

### Phase 2 — Supplier

Masters → Supplier.

Same buttons as customer. Coach: purchases and payments use this list, not the customer list.

User enters **Tutorial Supplier** and practice-saves.

### Phase 3 — Product

Masters → Product.

Buttons: New, Edit, Delete, Save, **Prices** (purchase price history — open once, do not add a price), Exit.

User enters **Tutorial FG**, unit KG. Script also keeps **Tutorial RM** in the tab list so later purchase lines have a raw material, without a second form unless the user wants one.

### Phase 4 — Packing material

Masters → Packing material.

Coach: types (reel, drum, coil) that go out on a dispatch and come back on an empty return. Buttons: list, New, Edit, Delete.

User confirms one practice type **Tutorial reel** and practice-saves. Real packing types on screen are only looked at.

### Phase 5 — Purchase Invoice

Vouchers → Purchase Voucher → Purchase Invoice (Ctrl+P).

Buttons: New, Modify, Delete, Save, Purchase Details, Print, Save+Print, Supplier Profile, Exit. Also Cash Purchase, Orders, Challans — name them, leave them off.

Fields: Supplier **Tutorial Supplier**, PUR A/c = first account already in the dropdown (selecting it does not insert an account), product **Tutorial RM**, qty **25**, rate **80**. Open Purchase Details once (G.R, order, transport). Practice-save.

Pass: tab holds `TUT-P-1` for 2,000. Coach: a real save would add stock and a supplier payable.

### Phase 6 — Bank

Masters → Bank.

Buttons: New, Modify, Delete, Save, Exit.

User enters **Tutorial Bank** and practice-saves. Used later only as a name on the receipt screen.

### Phase 7 — Sales Invoice

Vouchers → Sales Voucher → Sales Invoice.

Buttons: New, Modify, Delete, Save, Sale Details, Print, Save+Print, Customer Profile, Cash Sales, Exit.

Fields: Customer **Tutorial Customer**, product **Tutorial FG**, qty **10**, rate **100**. Cash Sales stays off. Open Sale Details once. Practice Save+Print (preview in the tab).

Pass: tab holds `TUT-S-1` for 1,000. Coach: a real save would remove stock and raise a customer debit.

### Phase 8 — Service Charges Invoice

Vouchers → Sales Voucher → Service Charges Invoice.

Same bar. No product qty. Amount **500**. Practice-save.

Coach: service invoice does not move stock.

### Phase 9 — Credit Note

Vouchers → Sales Voucher → Credit Note.

Against **TUT-S-1** from the tab. Product Tutorial FG, qty **2**. Practice-save.

Coach: a real credit note puts stock back and reduces that invoice.

### Phase 10 — Credit Note Without Inventory

Vouchers → Sales Voucher → Credit Note Without Inventory.

Customer Tutorial Customer, amount **100**. No product. Practice-save.

Coach: money only. Stock stays where it is.

### Phase 11 — Delivery Note

Vouchers → Sales Voucher → Delivery Note (same screen as Transactions → New Dispatch Slip).

Buttons on the slip: save and print, plus vehicle number. Fields: Customer **Tutorial Customer**, product **Tutorial FG**, qty **10**, packing **Tutorial reel**.

Practice-save. On the detail view, point at **Make Bill**. Do not press it. Coach: the slip is not a tax invoice. Stock leaves when the gate scans the slip, which this course does not do.

### Phase 12 — Export Invoice

Vouchers → Sales Voucher → Export Invoice.

Same grid as the sales invoice. Set Supply to an export type. Qty **1**, rate **100**. Practice-save.

Coach: export supply type is what changes. Stock behaviour matches a sales invoice on a real save.

### Phase 13 — Journal Debit Note

Vouchers → Sales Voucher → Journal Debit Note.

Customer Tutorial Customer, amount **100**. No product line. Practice-save.

Coach: extra customer debit. No stock.

### Phase 14 — Service Charges Purchase

Vouchers → Purchase Voucher → Service Charges Purchase.

Supplier Tutorial Supplier, amount **500**. Practice-save.

Coach: no stock, no inventory line.

### Phase 15 — Debit Note

Vouchers → Purchase Voucher → Debit Note (Ctrl+K).

Against **TUT-P-1**. Product Tutorial RM, qty **5**. Practice-save.

Coach: a real debit note sends stock back out and reduces that purchase.

### Phase 16 — Debit Note Without Inventory

Vouchers → Purchase Voucher → Debit Note Without Inventory.

Supplier Tutorial Supplier, amount **100**. Practice-save.

Coach: money only.

### Phase 17 — Purchase Challan

Vouchers → Purchase Voucher → Purchase Challan (Ctrl+H).

Supplier, product Tutorial RM, qty **10**. Leave Print Challan with Rate off after the coach names it. Practice-save.

Coach: a challan is a paper. It does not create a payable and does not move stock.

### Phase 18 — Journal Credit Note

Vouchers → Purchase Voucher → Journal Credit Note.

Supplier Tutorial Supplier, amount **100**. Practice-save.

Coach: supplier credit. No stock.

### Phase 19 — Receipt

Vouchers → New Receipt.

Buttons: New, Modify, Delete, Save, Print (F6 voucher, F7 slip), Exit. Fields: Cash selected, account **Tutorial Customer**, amount **1,000**, narration “Tutorial receipt”. Against bills: adjust **1,000** on `TUT-S-1` from the tab (the real bill grid may be empty, because that invoice was never saved — the coach shows the practice bill in the tab and accepts Adjust against that label).

Then switch Deposit to Bank once, name Tutorial Bank, cheque no, UPI, NEFT. Switch back to Cash and practice-save. Print both previews from the tab.

Coach: Cash posts to cash. Bank posts to the bank account. Adjust settles a bill. Adjust 0 would be on account. None of that is written.

### Phase 20 — Payment

Vouchers → New Payment.

Same buttons. Account **Tutorial Supplier**, cash, amount **2,000**, adjust against `TUT-P-1`. Practice-save and slip preview.

Coach: this is money out to the supplier.

### Phase 21 — Production entry

Transactions → New Production Entry.

Buttons: New, Modify, Save, Print, Exit. No Delete on this bar.

Fields: product **Tutorial FG**, qty **10**. Practice-save. Print preview.

Coach: a real entry adds finished goods to stock.

### Phase 22 — Empty packing return

Transactions → Empty packing return.

Buttons: New, Save, Print, Exit.

Fields: Customer **Tutorial Customer**, type **Tutorial reel**, qty **1**. Practice-save.

Coach: dispatch sent the reel out. This screen is how it comes back. The practice dispatch was not stored, so the real “with customer” report will not change.

### Phase 23 — Book Order

Transactions → Book Order.

Buttons: New, Modify, Delete, Save, Save+Print, Exit.

Fields: Kind Customer, party **Tutorial Customer**, product **Tutorial FG**, qty **10**, rate **100**. Name “Add processing cost” and leave it off. Practice-save.

On the detail screen, point at Confirm and Dispatch. Do not press them. Coach: a real booking reserves quantity. Confirm and Dispatch would move it toward a slip. Those actions are blocked while the cookie is set.

### Phase 24 — Other expense

Expenses → Other Expenses → New.

Amount **100**, narration **Tutorial expense**. Practice-save.

Coach walks the rest of the Expenses menu by name only: dashboard, ledger, electricity, employees, salary, dihadi, sales persons, commission. Pay and Cancel are named and not pressed. Those buttons move money on a real save, and the lock rejects them anyway.

### Phase 25 — Customer ledger (proof)

Reports → Customer Report → Customer Ledger.

No save control. Coach: search **Tutorial Customer**. The live ledger does not list them. The side panel, drawn from `sessionStorage`, lists `TUT-S-1`, the receipt, and the credit notes.

Then **Finish**:

- Delete `knoveraTutorial`
- Set `knoveraTutorialDone` for this tab
- Clear `knovera_tutorial`
- Writes work again

Exit at any phase does the same clear, and also sets `knoveraTutorialDone` for this tab so the welcome card stays away until a new tab or Company → Tutorial.

---

## Build order

1. **Lock.** Cookie, middleware, second check in each save view. Cookie on: POST to bill, purchase, receipt, party, booking, and other-expense returns 409 and row counts stay the same. Cookie off: a normal save still works.
2. **Welcome card and Company → Tutorial.** Start, Exit, and the picker. Exit never calls logout.
3. **Coach plus practice save.** One static step file per phase. Strip `action` while the cookie is set.
4. **Phases 1–7.** Customer through sales invoice.
5. **Phases 8–18.** Remaining sales and purchase vouchers.
6. **Phases 19–25.** Receipt, payment, production, empty return, booking, other expense, ledger proof.
7. **Tests.** No migration. No new column. Cookie off: existing voucher tests still pass.

Mobile (`/app/`) is out of the first build. The cookie lock still applies on mobile write routes so a practice session cannot save from the phone app.

---

## Out of scope

- Seeding or wiping `ytna_dev` for this course
- A second database, a schema, or an `is_practice` column
- Storing “finished the tutorial” or “pressed Exit” on `User` or `UserAccess`
- Letting Save hit the real view and undoing it later
- A forced sample entry for company settings, users, 2FA, PDF formats, gate scan, chat, electricity pay, salary pay, or commission pay
