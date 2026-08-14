# Orflax Stockflow

Web app + mobile app + PostgreSQL. Production weighing on an RS-232 heavy-duty scale. Dispatch is manual, with an A4 slip QR scanned at the gate.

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
2. Save dispatch. Stock is **not** reduced yet.
3. Print on **A4**:
   - Dispatch slip only
   - Bill only
   - Bill + dispatch together
4. Dispatch slip has a **QR code** (not per-unit barcodes).
5. Gate **mobile scan** of that QR → stock reduced, dispatch marked gated.
6. Dispatch slips convert to **bills** in the app. Slip and bill are different documents.

## Masters (all in this system)

- Products (add / edit)
- Customers / parties
- Entry batches and weigh lines
- Dispatches, bills, stock
- Users and stations

## Apps

- **Desktop web:** entry, dispatch, billing, masters, monitoring
- **Mobile:** gate QR scan + live stock / dispatch monitoring
- **Scale agent** on the weigh PC: RS-232 PRINT → API (RSA / RS-232 industrial scale)

## Print

Normal **A4** printer only. No label printer. No barcode on each unit.

## Vehicle number

Mandatory on dispatch. Validate Indian formats such as `AA00AA0000` and older `AA00A0000` / `AA00AA0000` variants (allow Bharat series `##BH####AA` if needed later).
