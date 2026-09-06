# Orflax Stockflow

Web app (office desktop + gate phone browser) + PostgreSQL. Production weighing on an RS-232 heavy-duty scale. Dispatch is manual, with an A4 slip QR scanned at the gate.

UI display name: **Knovera**. No native mobile app — gate is `/gate/` in the browser. Scale agent (PRINT → API) is the missing station piece; the API already exists.

## Two jobs

### 1. Entry (production)

1. Open a batch and choose the product.
2. Default **10 units** on the scale. Operator places 10 pieces, presses **PRINT**.
3. Server stores: product, batch, **unit count = 10**, **total weight**, timestamp, `entry_mode = machine`.
4. Repeat PRINT until the run is done.
5. User **closes the batch**. Prompt: **any remainder units?**
6. If yes: operator enters remainder count (e.g. 3), places those on the scale, **PRINT**. Same log with that unit count. Stock updates.
7. Weights **over 100 kg** (or small lots skipped off the scale): **manual** weight/units, tagged `entry_mode = manual`.

### 2. Dispatch (manual for now)

1. Fill party (customer), lines (product + qty/weight), **transport name**, **vehicle number** (mandatory, Indian format check).
2. Save publishes the slip and notifies gate. Stock is **not** reduced yet. Blank-bill stubs stay Draft until lines exist.
3. Print on **A4**:
   - Dispatch slip only (QR on the slip)
   - Bill is a separate document (sales voucher); print from the bill
4. Dispatch slip has a **QR code** (not per-unit barcodes).
5. Gate **phone** opens `/gate/`, scans that QR (lookup then confirm) → stock reduced, dispatch marked gated. Typed slip no is a fallback.
6. Dispatch slips convert to **bills** in the app (`Bill.dispatch` is required). Slip and bill are different documents. Billed ≠ gated.

## Masters (all in this system)

- Products (add / edit), BOM, per-customer customised SKUs
- Customers / suppliers (immutable codes)
- Entry batches and weigh lines
- Dispatches, bills, bookings, stock
- Users and grants, stations

## Apps

- **Desktop web:** entry, dispatch, billing, masters, monitoring
- **Gate phone web:** QR scan + confirm at `/gate/`
- **Scale agent** on the weigh PC: RS-232 PRINT → `POST /api/scale/print/` (RSA / RS-232 industrial scale)

## Print

Normal **A4** printer only. No label printer. No barcode on each unit.

## Vehicle number

Mandatory on dispatch. Validate Indian formats such as `AA00AA0000` and older `AA00A0000` / `AA00AA0000` variants (allow Bharat series `##BH####AA` if needed later).
