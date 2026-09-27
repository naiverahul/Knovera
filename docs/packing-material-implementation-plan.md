# Packing Material — revised architecture: phase-by-phase implementation plan

**Status:** planning only, no code changed.
**Inputs:** `docs/packing-material-architecture-plan.md` (target architecture, fresh-DB mandate), `docs/empty-packing-audit.md` (current-state bugs B1–B5, risks R1–R6).
**Method:** read `core/models.py`, `core/returnable.py` in full; `core/views.py` packing entry points; `core/access.py` URL_FEATURES.

---

## Current-state map (what exists today)


| Concept                | Model / field today                                                                                                         | Problem per audit                                                                                                                                       |
| ---------------------- | --------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Packing master         | `PackagingType` (code, name, `tare_kg`, `rate_qty_code`)                                                                    | `tare_kg` is used as `weight = qty × tare_kg` on dispatch print (`returnable.dispatch_line_print_rows`) — the exact anti-pattern the target doc forbids |
| Movement ledger        | `ReturnableLedger` (packaging_type, party, delta_qty, `location` EMPTY/LOADED, reason, dispatch/empty_return/production FK) | No weight column at all. `location=LOADED` is written nowhere (dead bucket). Plant and customer never reconcile (B1)                                    |
| Category gate          | `ProductCategory.tracks_returnable_packaging` + M2M `packaging_types`                                                       | Auto-flips on rate-variable save, inconsistent with dispatch-time filtering, skipped once a bill exists (R5, R6)                                        |
| Dispatch packing       | `DispatchLine.packing_qty` JSONField `{code: qty}`                                                                          | No weight; gated-slip edits bypass `sync_dispatch_issue` (B4)                                                                                           |
| Bill packing           | `BillPackingLine` (bill_line, packaging_type, qty)                                                                          | No weight; rate-sheet reel count silently overrides entered payload (R4)                                                                                |
| Packing purchase       | `views.packaging_receive` → bare `ReturnableLedger(reason=PURCHASE)`                                                        | Not linked to `Purchase`, no supplier/date/GST (R1); URL unmapped → superuser-only (B2)                                                                 |
| Production consumption | `ProductionEntryLine.packing_qty` → `sync_production_packing` decrements `EMPTY` only                                       | This is the root cause of B1: dispatch never debits plant, so plant and customer accounts are two disconnected ledgers                                  |
| Empty return           | `EmptyReturnLine` (qty only) → `post_empty_return`                                                                          | No weight; no cap against outstanding (R2); `Dispatch.cancel` after a return drives customer qty negative (B3)                                          |


---



## Target model (per architecture doc, mapped onto this codebase)

- `PackingMaterial` replaces `PackagingType` — drop `tare_kg`, drop `rate_qty_code` fallback. Keep `short_label`/`sort_order` (print-only, not a weight input).
- `PackingTransaction` replaces `ReturnableLedger` — drop `location`/`Location` (no Loaded bucket — Dispatch is the only plant-debiting event, matching the doc's worked example: Purchase → Plant, Dispatch → Plant −, Customer +, Return → Customer −, Plant +). Add `actual_weight_kg` alongside `quantity`. Keep the append-only design (it's correct) and the `dispatch` / `empty_return` / add `purchase` source FKs.
- **Production no longer touches packing.** The doc's transaction model only lists Purchase / Dispatch / Return. Today's production-consumes-empty-store step is exactly what breaks the plant/customer conservation invariant (B1). This is a deliberate, doc-driven removal, not a preserved legacy behavior — production entries stop carrying `packing_qty`.
- `ProductCategory` loses `tracks_returnable_packaging` and `packaging_types` M2M entirely — no more category-based gating of what's allowed on a dispatch line (this gate is already inconsistently enforced per R5/R6). `RateVariable.packaging_type` stays — it's the legitimate **read-only** link the doc's diagram shows (formula reads packing counts).
- `DispatchLine.packing_qty` JSON → a real child table `DispatchPackingLine(dispatch_line, packing_material, qty, actual_weight_kg)` — weight becomes an entered fact, not a derived one.
- `BillPackingLine` gains `actual_weight_kg`, populated by copying the dispatch snapshot (no re-entry, per doc).
- `EmptyReturnLine` gains `actual_weight_kg`; return is capped at outstanding qty **and** weight.
- `PurchaseLine` gains a nullable `packing_material` FK (mutually exclusive with `product`) so packing purchases flow through the existing `Purchase` header (party, date, supplier bill, GST) instead of the bare `packaging_receive` form — reuses the existing voucher machinery instead of building a parallel one.

---



## Migration strategy

Per the fresh-DB mandate: **drop and recreate**, not `AlterField` chains.

- `PackagingType` → `PackingMaterial`: simple rename + drop 2 columns. A straight Django migration (`RenameModel` + `RemoveField`) is fine here — no destructive complexity.
- `ReturnableLedger` → `PackingTransaction`: structural shape changes (drop `location`, rename `delta_qty`→`quantity`, add `actual_weight_kg`, add `purchase` FK). **Drop the table and recreate from the new model** in one migration (`migrations.RunSQL`/model delete + create) rather than a multi-step `AlterField` sequence — cleaner, and there's no data to preserve.
- `DispatchLine.packing_qty` JSON → `DispatchPackingLine` table: additive (new table), then drop the JSON column in the same phase once nothing reads it.
- `ProductCategory.tracks_returnable_packaging` / `packaging_types`: straight `RemoveField`.
- No backfill phase, no dual-write period, no compatibility shims — per the "no legacy data requirement" section of the architecture doc.

---



## Phases



### Phase 0 — Access map fix (no schema)

**Objective:** stop the superuser-only trap (B2) before anything else changes, since it's independent and currently blocks office users.
**Files:** `core/access.py` (`URL_FEATURES`).
**Schema changes:** none.
**Implementation:** map `packaging-receive` → `products` (or whatever grant governs packing entry post-Phase 9), map `report-reel-ledger` → `report.stock`.
**Tests:** extend existing access tests (if any) asserting non-superuser office role can reach both URLs.
**Acceptance:** office user with `products`/`report.stock` grants gets 200, not 403.
**Dependencies:** none — ships first, independently of the rest.
**Do not touch:** any model or view logic.

---



### Phase 1 — `PackingMaterial` model

**Objective:** replace `PackagingType` with the clean master (no weight fields).
**Files:** `core/models.py` (`PackagingType` class), new migration.
**Schema changes:** `RenameModel(PackagingType → PackingMaterial)`; `RemoveField(tare_kg)`; `RemoveField(rate_qty_code)`. Keep `code`, `name`, `short_label`, `sort_order`, `is_active`.
**Implementation:** rename class + `DEFAULTS` seed data (drop `tare_kg`/`rate_qty_code` keys); update every `PackagingType` reference across `core/models.py`, `core/returnable.py`, `core/views.py`, `core/forms.py`, `core/admin.py` to `PackingMaterial`.
**Tests:** update `core/tests_returnable.py` fixtures; add a smoke test that `PackingMaterial.ensure_defaults()` seeds White/Black/Charak with no weight field.
**Acceptance:** `python manage.py check`; existing packaging-type admin/list views load.
**Dependencies:** none.
**Do not touch:** `ReturnableLedger` yet (Phase 2).

---



### Phase 2 — `PackingTransaction` model (replaces `ReturnableLedger`)

**Objective:** the two-account ledger with independent qty/weight, no Loaded bucket.
**Files:** `core/models.py` (`ReturnableLedger`, `ReturnableLedger.Reason`, `ReturnableLedger.Location`), new migration.
**Schema changes:** drop `ReturnableLedger` table, create `PackingTransaction`: `packing_material` FK, `party` FK (null=plant), `quantity` Decimal, `actual_weight_kg` Decimal, `transaction_type` (PURCHASE / DISPATCH_ISSUE / EMPTY_RETURN / ADJUSTMENT / SCRAP / OPENING — drop `PRODUCTION`), `dispatch` FK null, `empty_return` FK null, `purchase` FK null (new), `note`, `created_by`, `created_at`. **No** `location` **field.**
**Implementation:** this phase only changes the model shape. Do not yet rewire `core/returnable.py`'s posting functions — that happens per-caller in later phases so each phase stays small and testable. Add a thin compatibility shim only inside this phase's own migration test (not permanent code) to confirm the table creates cleanly.
**Tests:** model-level test creating a `PackingTransaction` row and asserting the plant/customer balance helpers (`plant_qty`, `customer_qty` — to be rewritten in Phase 4) can query it.
**Acceptance:** `makemigrations --check` clean; table exists with correct columns.
**Dependencies:** Phase 1 (FK to `PackingMaterial`).
**Do not touch:** `core/returnable.py` posting logic — that's Phases 4–8. Existing callers will be broken until those land; this phase is expected to leave `core/returnable.py` non-functional until Phase 4 — acceptable only because this is a short-lived intermediate state within one PR, not a shipped state. If phases must ship independently, merge Phase 2 and Phase 4 as one PR.

---



### Phase 3 — `ProductCategory` packing-gate removal

**Objective:** stop `ProductCategory` from owning/gating packing material (root fix for R5, R6).
**Files:** `core/models.py` (`ProductCategory.tracks_returnable_packaging`, `.packaging_types`, `.PACKING_BY_CODE`, `.apply_known_packing_defaults`); `core/returnable.py` (`allowed_type_codes`, `allowed_packing_types`, `sync_category_packing_from_variables`); `core/views.py` (dispatch-form packing-type dropdown), `core/management/commands/seed_demo_reels.py`, `seed_ytna_dev.py`.
**Schema changes:** `RemoveField(tracks_returnable_packaging)`, drop M2M `packaging_types` table.
**Implementation:** dispatch line packing dropdown now lists all active `PackingMaterial` unconditionally (already the de facto behavior per R5 — this makes it explicit and consistent instead of half-gated). `RateVariable.packaging_type` FK is untouched — it remains the sole, read-only, formula-facing link. `_totals_from_dispatch`'s category-based filtering goes away entirely (also removes the "skipped once billed" inconsistency, since there's nothing left to skip).
**Tests:** remove/replace tests asserting category-gated dropdown filtering (`test_kg_line_accepts_any_named_packing` becomes the *only* behavior, not an inconsistency); update seed commands.
**Acceptance:** dispatch form offers every active packing material regardless of product category; rate-formula reel-count mapping still works via `RateVariable.packaging_type`.
**Dependencies:** Phase 1.
**Do not touch:** `RateVariable`, `RateFormula`, rate engine math.

---



### Phase 4 — Dispatch packing lines become a real table + wire to `PackingTransaction`

**Objective:** weight becomes an entered fact on dispatch; dispatch is the sole plant-debiting event (this is the structural fix for B1).
**Files:** `core/models.py` (`DispatchLine.packing_qty`, new `DispatchPackingLine`), `core/returnable.py` (`_totals_from_dispatch`, `post_dispatch_issue`, `sync_dispatch_issue`, `reverse_dispatch_issue`, `format_packing`, `packing_entries`, `dispatch_line_print_rows`), `core/forms.py`, `core/views.py` (`dispatch_form`), dispatch templates.
**Schema changes:** new `DispatchPackingLine(dispatch_line FK, packing_material FK, qty, actual_weight_kg)`; drop `DispatchLine.packing_qty` JSONField once the new table is wired.
**Implementation:**

- Dispatch form: per line, packing material rows now take qty **and** weight as two entered numbers (no more `qty × tare_kg`).
- `post_dispatch_issue`/`sync_dispatch_issue` post **two** `PackingTransaction` rows per material per sync: `-qty/-weight` at plant (party=null), `+qty/+weight` at customer (party=dispatch.party) — this is what closes B1, since it's now symmetric by construction.
- `dispatch_form` view must call `sync_dispatch_issue` on every POST while `gated_at` is set (fixes B4 — today only a billed bill save triggers this).
- Lock `party` edits after gate (part of fixing B3's party-change case) — reject a party change on `dispatch_form` once `gated_at` is not null.
**Tests:** rewrite `PackingFullCycleTests` in `core/tests_returnable.py` for the new conservation invariant: plant + customer == opening + purchases (no more "produce 40" step, no more Loaded column); add a test for gated-slip line edit updating the ledger without a bill save; add a test that party cannot change post-gate.
**Acceptance:** `test_full_cycle_ledger`-equivalent passes with plant_qty + customer_qty conserved through purchase → dispatch → return with no intermediate production step.
**Dependencies:** Phases 1–3.
**Do not touch:** finished-goods `StockLedger` posting on dispatch — unrelated stock, not in scope.

---



### Phase 5 — Remove production packing consumption

**Objective:** delete the dead-end EMPTY-only production debit that never meets the customer side (this is what phase 4 makes obsolete, but the field/function still exist until removed here).
**Files:** `core/models.py` (`ProductionEntryLine.packing_qty`), `core/returnable.py` (`sync_production_packing`), production form/template, `core/views.py` production entry handling.
**Schema changes:** `RemoveField(ProductionEntryLine.packing_qty)`.
**Implementation:** remove the packing input from the production voucher UI; delete `sync_production_packing` and its call sites (`ProductionEntryLine.save`/`delete` no longer call it).
**Tests:** delete/replace production tests that assumed empty-store debits on production; confirm production voucher save/delete no longer touches `PackingTransaction`.
**Acceptance:** producing finished goods has zero effect on packing balances; only Purchase/Dispatch/Return move packing stock.
**Dependencies:** Phase 4 (dispatch must already be the debiting event before production's debit is safe to remove).
**Do not touch:** BOM raw-material consumption on production — unrelated.

---



### Phase 6 — Bill packing snapshot (qty + weight)

**Objective:** bill inherits dispatch's packing qty and weight as a frozen snapshot; no manual re-entry; drop the rate-sheet-overrides-payload bug (R4) now that packing isn't gated by category.
**Files:** `core/models.py` (`BillPackingLine`), `core/returnable.py` (`effective_packing_qty`, `set_line_packing_from_qty`, `save_bill_packing_from_payload`, `sync_line_packing_with_rate_calc`, `packing_qty_from_bill_line`, `backfill_bill_packing_from_rate` — delete, no legacy bills to backfill).
**Schema changes:** `AddField(BillPackingLine.actual_weight_kg)`.
**Implementation:** `BillPackingLine` rows are copied verbatim (qty + weight) from `DispatchPackingLine` at bill-from-dispatch time and at `ensure_dispatch_slip` time — one direction, dispatch → bill, never the reverse override. Rate-sheet reel-count inputs remain read-only display/formula inputs (via `RateVariable.packaging_type`) and do not rewrite `BillPackingLine`.
**Tests:** replace `test_save_bill_packing_uses_rate_reel_count` (this behavior is being removed by design) with a test asserting bill packing lines match the dispatch snapshot exactly, weight included.
**Acceptance:** billing a dispatch with 8 white reels / 18.4 kg produces a `BillPackingLine` of qty=8, weight=18.4 — not the rate-sheet's `no_of_reels` value.
**Dependencies:** Phase 4.
**Do not touch:** rate formula evaluation itself (`core/rate_engine.py`).

---



### Phase 7 — Credit note & bill-delete packing reversal (fixes B5)

**Objective:** an inventory credit note or bill delete must reverse the packing side, not just finished-goods kg.
**Files:** `core/models.py` (`Bill.sync_return_stock`, `Bill.delete`), `core/returnable.py` (new `reverse_bill_packing` helper).
**Schema changes:** none.
**Implementation:** when `sync_return_stock` posts a `SALES_RETURN`, post a matching `PackingTransaction` (customer −, plant +) for the returned line's packing snapshot; on `Bill.delete`, reverse any still-open dispatch packing transactions for that bill's dispatch before/alongside the existing stock reversal.
**Tests:** credit-note test asserting customer packing balance drops and plant balance rises by the returned line's qty/weight; bill-delete test asserting packing ledger nets to zero.
**Acceptance:** returning goods on a credit note also returns packing; deleting a bill leaves no orphaned packing debt.
**Dependencies:** Phase 4, Phase 6.
**Do not touch:** the finished-goods stock reversal logic already there — only add the packing counterpart.

---



### Phase 8 — Empty return: weight + cap against outstanding

**Objective:** returns carry weight; prevent over-return (R2, part of the doc's "prevent over-return" invariant).
**Files:** `core/models.py` (`EmptyReturnLine`), `core/returnable.py` (`post_empty_return`), `core/views.py` (`empty_return_form`), `core/forms.py`.
**Schema changes:** `AddField(EmptyReturnLine.actual_weight_kg)`.
**Implementation:** `empty_return_form` validates each line's qty and weight against `customer_qty(party, packing_material)` (and its weight equivalent) before allowing `post()`; posting still writes the two-sided `PackingTransaction` (customer −, plant +) but now with weight too.
**Tests:** test that a return exceeding outstanding qty/weight is rejected with a clear error; test partial return still works.
**Acceptance:** cannot return more than a customer's outstanding balance in either qty or weight.
**Dependencies:** Phase 4.
**Do not touch:** `EmptyReturn` header fields, slip numbering.

---



### Phase 9 — Packing purchases through the `Purchase` voucher

**Objective:** close R1 — packing purchases get supplier, date, GST like any other purchase, without treating packing material as a `Product` (per the doc's explicit prohibition).
**Files:** `core/models.py` (`PurchaseLine` — add `packing_material` FK; `post_stock`/`reverse_stock` branch), `core/forms.py` (purchase line form), `core/views.py` (`packaging_receive` — retire or narrow to OPENING/ADJUSTMENT only).
**Schema changes:** `AddField(PurchaseLine.packing_material, null=True, blank=True)`; add a check constraint or clean() rule that exactly one of `product`/`packing_material` is set when either is set.
**Implementation:** `PurchaseLine.post_stock()` branches: if `packing_material_id`, create a `PackingTransaction(PURCHASE)` at plant (qty + weight both entered on the line) instead of a `StockLedger` row; `reverse_stock()` mirrors this. `packaging_receive` view either goes away (purchases now use the `Purchase` voucher) or is kept narrowly for `OPENING`/`ADJUSTMENT`/`SCRAP` only, clearly separated from real purchases.
**Tests:** purchase invoice with a packing line posts a `PackingTransaction`, not a `StockLedger` row; debit note against a packing purchase line reverses it correctly.
**Acceptance:** a packing purchase has supplier, date, GST like any invoice, and lands in `PackingTransaction`, never `StockLedger`.
**Dependencies:** Phase 2, Phase 4.
**Do not touch:** `Purchase` header totals/GST calculation — reuse as-is.

---



### Phase 10 — Cancel-after-return fix (B3, remaining half)

**Objective:** cancelling a gated slip after some/all of its packing has already been returned must not drive the customer balance negative.
**Files:** `core/models.py` (`Dispatch.cancel`), `core/returnable.py` (`reverse_dispatch_issue`).
**Schema changes:** none.
**Implementation:** `reverse_dispatch_issue` must cap the reversal per material at `min(originally issued, current customer balance)` rather than always reversing the full original issue — if the customer already returned some/all, only reverse what's still outstanding.
**Tests:** issue 40 → return 40 → cancel: customer balance stays at 0, not −40 (this is the exact scenario in the audit's conservation table).
**Acceptance:** no code path can drive a customer packing balance negative via cancel.
**Dependencies:** Phase 4, Phase 8.
**Do not touch:** the finished-goods stock reversal branch of `Dispatch.cancel`.

---



### Phase 11 — Reports, seed commands, final cleanup

**Objective:** everything downstream of the ledger reflects the new shape; remove now-dead code.
**Files:** `core/views.py` (`report_reel_ledger` — drop `location` column/filter), `core/stock_reports.py`/`core/detail_reports.py` if they reference packing, `core/management/commands/seed_demo_reels.py`, `seed_ytna_dev.py`, `core/tests_returnable.py` (full rewrite), `core/admin.py`.
**Schema changes:** squash the Phase 1–10 migrations into one clean migration file for the packing subsystem (optional, for readability — not required functionally).
**Implementation:** `report_reel_ledger` shows qty and weight columns, no Loaded/Empty split; row caps (200/1000) reviewed — raise or paginate properly rather than silently truncating, since this was flagged as a nit but is now more visible with weight columns added.
**Tests:** full `tests_returnable.py` suite green against the new model; a fresh `migrate` from zero produces the target schema with no errors.
**Acceptance:** `python manage.py test core` green; a clean `python manage.py migrate` on an empty DB succeeds; seed commands run without referencing removed fields.
**Dependencies:** all prior phases.
**Do not touch:** unrelated report modules (party reports, GST reports) beyond removing packing references if any exist.

---



## What's explicitly out of scope (per the fresh-DB mandate)

- No historical data backfill, no legacy weight reconstruction, no dual-write/compatibility period between old and new ledger shapes.
- No preservation of `ProductCategory.PACKING_BY_CODE` hardcoded copper-family mappings — categories get reconfigured by hand post-migration.
- No preservation of the Loaded/Empty split — it's structurally dead code today (audit confirms `Location.LOADED` is never written) and is dropped, not migrated.





