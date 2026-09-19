# Empty packing material — full-flow audit

**Date:** 2026-09-19  
**Scope:** Make packing type → category opt-in → receive / expense purchase → production → dispatch → bill → empty return → reel ledger  
**Sources:** `core/returnable.py`, `PackagingType` / `ReturnableLedger` / `EmptyReturn`, packaging / empty-return / production / dispatch / bill views, `core/tests_returnable.py`  
**Method:** Investigate-first. No code changed.

---

## Headline

This is not one packing stock. It is **two uncoupled ledgers**:

| Account | What moves it |
|---|---|
| Plant empty store | Receive + empty return − production |
| Customer outstanding | Gate issue − empty return |

Dispatch does **not** consume plant packing. Production does **not** create “loaded on stock”. Expense purchase never feeds the reel ledger.

Office mental model: buy empties → empty store → production loads finished goods → dispatch issues → bill → customer returns. The code does something else.

---

## Actual cycle

### 1. Make packing type

`PackagingType` at `/packaging/`. White / Black / Charak auto-seed via `PackagingType.ensure_defaults()`. Code is locked after create.

Tare on this master (`tare_kg`) is **dispatch tare only**. Invoice net weight still uses the rate-sheet formula. Charak tare defaults to `0`.

### 2. Add to product category

Two independent gates:

- `ProductCategory.tracks_returnable_packaging` + M2M `packaging_types`
- `RateVariable.packaging_type` on the rate sheet

Saving a packing flag on the rate sheet auto-turns `tracks_returnable_packaging` on (`sync_category_packing_from_variables`). Unchecking the category checkbox does **not** drop flagged variables, so packing still appears on production / dispatch / bill.

`apply_known_packing_defaults` (used by `seed_demo_reels`) overwrites live mappings for `copper` / `copper-finished` / `copper-charak-finished`.

### 3. Receive / expense purchase

`packaging_receive` posts `ReturnableLedger` with reason `purchase`. Qty + free-text note only.

- **Not** the expense module (`core/expense.py` has zero packing references)
- **Not** a purchase voucher
- No supplier, rupees, GST, or document date
- Cannot backdate; stamp is `created_at`
- `Reason.OPENING` and `Reason.SCRAP` exist on the model and have no UI

Buying a reel SKU as a normal product on a purchase voucher is a **second, unlinked** stock. It does not add empty-store qty.

Access bug: `packaging-receive` is unmapped in `URL_FEATURES` → `__unknown__` → **superuser only**. The receive form sits on `packaging-type-list` (products grant). Office users see the form; POST `/packaging/receive/` is 403.

### 4. Production entry

`sync_production_packing` writes **negative** deltas on `Location.EMPTY` only.

`Location.LOADED` is never written. The “Loaded on stock” column on packing masters and packing-with-customers is always `0`.

Empty store may go negative (documented on the receive screen; `test_production_empty_may_go_negative`). Production UI shows empty-store qty in a tooltip and does **not** block over-use. Server does not reject packing types that are not allowed on the product’s category.

Production packing reverses on voucher delete.

### 5. Dispatch, then gate

`post_dispatch_issue` credits the **customer** only. Plant empty / loaded unchanged.

Dispatch packing qty is independent of production consume. You can issue more packing than production used.

The dispatch packing dropdown lists **every** active type. Ungated gate post then skips types not allowed on the category (`_totals_from_dispatch`). After a bill exists, that filter is skipped, so billed packing of a “wrong” type still hits the ledger.

Gate packing post is idempotent.

Gated unbilled slip: packing edits on the dispatch form save JSON only. Ledger stays at gate-time counts until a billed bill save calls `sync_returnable_packing`. `Dispatch.is_editable` is only “not cancelled”.

Change party after gate: `sync_dispatch_issue` filters `party_id=current party`, so the old party’s issue is never reversed.

Non-kg lines drop `packing_qty` (tare is kg-only). Booking has no packing.

### 6. Bill

`effective_packing_qty` prefers rate-sheet inputs over `BillPackingLine` / posted `packing_json`. If any mapped rate input is present, the rate-sheet reel count wins.

Bill-from-dispatch seeds rate qty codes from slip packing. Bill-first `ensure_dispatch_slip` sets `weight_kg = line.units` (net), so print gross = net while packing tare still shows.

Changing “No. of reels” on an already-gated billed slip rewrites customer outstanding.

Inventory credit note restores finished kg (`sync_return_stock`). `ReturnableLedger` is untouched. Customer still “holds” packing for goods that came back. `Bill.delete` also does not reverse packing; the dispatch OneToOne stays issued.

### 7. Empty return

`post_empty_return`: −customer +plant empty. Posted = view only. No reverse, no delete UI.

Lookup shows “With party” outstanding. POST does **not** cap qty against outstanding. Duplicate type lines both post (`EmptyReturnLine` has no unique `(return, type)`).

Ledger FK is `SET_NULL` if the header is deleted in admin, so orphan rows remain.

Empty-return list is capped at 200 rows. Packing ledger is capped at 1000. `report-reel-ledger` is also unmapped → superuser only (nav under Reports is a trap for office users).

---

## Conservation example (White, NOS)

Proof: `PackingFullCycleTests.test_full_cycle_ledger` (receive 100 → produce 40 → empty 60, loaded 0, customer 40 → return 40 → empty 100).

| Step | Empty store | Loaded | Customer | Implied world |
|---|---|---|---|---|
| Receive 100 White | 100 | 0 | 0 | 100 |
| Produce 40 | 60 | 0 (UI implies 40) | 0 | 60 at plant |
| Dispatch 40 | 60 | 0 | 40 | 100 if you add empty + customer |
| Dispatch 50 (over-issue) | 60 | 0 | 50 | 110 — packing invented |
| Empty return 40 | 100 | 0 | 0 | 100 |
| Then cancel that slip | 100 | 0 | −40 | 60 — broken |

Cancel-after-return: issue 40, return 40, cancel slip → customer **−40** (`reverse_dispatch_issue` posts an `ADJUSTMENT` without checking later returns).

---

## Findings

### Bugs

**B1 — Conservation** (`core/returnable.py` 617–658, 528–543)

Plant and customer packing never meet. Production burns empty store. Dispatch mints customer debt from nothing. Loaded bucket is dead.

**B2 — Access** (`core/access.py` `URL_FEATURES`)

`packaging-receive` and `report-reel-ledger` unmapped → `__unknown__` → superuser only. Office with products / report.stock grant cannot receive or read the trail.

**B3 — Cancel after return / party change** (`Dispatch.cancel` + `reverse_dispatch_issue`)

Cancel after empty return drives customer qty negative. Changing party after gate leaves packing on the old party.

**B4 — Gated dispatch edit** (`dispatch_form` vs `gate_scan`)

`dispatch_form` POST never calls `sync_dispatch_issue`. Gated unbilled packing edits drift from the ledger until a billed bill save.

**B5 — Credit notes / bill delete** (`Bill.sync_return_stock`)

Credit note returns kg, never packing. Bill delete does not reverse packing.

### Risks

**R1 — No expense join** (`views.packaging_receive` + `expense.py`)

No expense / purchase voucher path into the reel ledger. No supplier, amount, GST, or document date.

**R2 — Empty return is write-once and uncapped** (`empty_return_form` + `post_empty_return`)

Lookup is advisory. No unpost. Admin delete orphans ledger rows.

**R3 — Two tares** (`DispatchLineForm` vs rate engine)

Slip net = gross − `PackagingType.tare_kg`. Invoice qty = rate-sheet formula (often a different kg). Bill-created slips print gross = net.

**R4 — Rate sheet overwrites packing payload** (`effective_packing_qty` + `save_bill_packing_from_payload`)

`test_save_bill_packing_uses_rate_reel_count`: payload white 8 → stored 4 from `no_of_reels`.

**R5 — Allowed types are inconsistent** (`allowed_type_codes` + `_totals_from_dispatch`)

Dispatch UI offers every active type. Ungated gate filters to category. After bill, filter is skipped. `test_kg_line_accepts_any_named_packing` allows Charak on White/Black finished.

**R6 — Category defaults can wipe custom flags** (`category_set_packing` vs `sync_category_packing_from_variables`)

Rate-sheet save forces tracking on. `ProductCategory.PACKING_BY_CODE` + `apply_known_packing_defaults` overwrite copper families.

### Nits

Empty returns capped at 200. Ledger capped at 1000. `Readme_files` silent. URLs still say `/reels/`. Booking has no packing. Non-kg dispatch lines drop packing. Production tooltip does not block over-use.

---

## What still works

Covered by tests:

- Gate packing post is idempotent
- Production packing sync is incremental and reverses on delete
- Bill-from-dispatch seeds rate qty codes from slip packing
- Rate-sheet packing flag persists and maps to `PackagingType`
- Empty return, posted once, does move customer → plant empty

Intentional (documented in UI):

- Packing is not copper kg. `StockLedger` never holds reel NOS
- Empty store may go negative
- Empty return is not a copper purchase
- Product form has no packing column — category owns the opt-in
- Posted empty return is frozen

---

## If the factory mental model must match the code

Do not mix these until the ledger is one stock:

- Buying reels on an expense or purchase voucher today does **not** add empty-store qty
- Recording packing only on dispatch, without production, does **not** reduce plant empties
- Returning more than outstanding, or cancelling after a return, prints a negative customer balance

Suggested fix order:

1. Map `packaging-receive` + `report-reel-ledger` to `products` / `report.stock` — office users cannot receive or read the trail today unless superuser.
2. Either write EMPTY → LOADED on production and LOADED → customer on gate, **or** drop the Loaded column — the UI currently lies.
3. Cap empty return at outstanding; reverse packing on credit note and on slip cancel-after-return — stops negative customer accounts.
4. Call `sync_dispatch_issue` from `dispatch_form` when `gated_at` is set; lock party after gate — stops silent ledger drift.
5. If expense purchase of reels is required: post `ReturnableLedger.PURCHASE` from that voucher, with date + party — closes the missing step in the requested flow.
