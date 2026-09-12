# Order Booking System — How It Works

Report of the booking / order-hold flow in Orflax Stockflow, based on current code (`Booking`, `BookingLine`, `booking_position`, API, office UI, mobile).

**Not** a dispatch challan and **not** a bill. Booking is a standing commercial commitment that overlays stock demand until lines are drawn (billed / purchased) or a linked slip is gated.

---

## Purpose

| Kind | Party | Document no. | Stock effect |
|------|--------|--------------|--------------|
| **Sale** (`sale`) | Customer (or both) | `BKyymm####` e.g. `BK26090001` | Overlay: remaining committed qty counts against available FG; may exceed on-hand |
| **Purchase** (`purchase`) | Supplier (or both) | `POyymm####` e.g. `PO26090001` | No stock hold; remaining qty = **incoming** supply |

Serial restarts each calendar month (`yy` + `mm` + 4-digit seq).

---

## Data model

### `Booking` (`core/models.py`)

| Field | Role |
|-------|------|
| `booking_no` | Unique slip id (auto on save) |
| `party` | Customer or supplier |
| `kind` | `sale` \| `purchase` |
| `booking_date` | Document date |
| `required_date` | Optional delivery date (FIFO priority) |
| `status` | Lifecycle (below) |
| `notes` | Free text ≤ 200 |
| `dispatch` | Optional 1:1 link to a dispatch slip (sale only) |
| `reserved_at` / `fulfilled_at` | Timestamps |
| `created_by` | User |

### `BookingLine`

| Field | Role |
|-------|------|
| `product`, `qty` | SKU + booked quantity (3 dp) |
| `booked_rate` | Locked commercial rate |
| `default_rate`, `unit_cost`, `on_hand`, `available` | Snapshot at create time |
| `category`, `category_name`, `goods_type` | Category snapshot |
| `rate_calc` | Rate-engine JSON snapshot (same shape as bill lines) |

**Remaining qty** = `qty − drawn`. Drawn comes from:

- Sale → `BillLine.booking_line` (`bill_draws`)
- Purchase → `PurchaseLine.booking_line` (`purchase_draws`)

No `StockLedger` row is written for a booking itself.

---

## Status lifecycle

```
draft ──confirm──► confirmed ──partial draws──► partial ──fully drawn / gate──► fulfilled
   │                  │              │
   └──── cancel ──────┴──────────────┘  (fulfilled cannot cancel)
```

| Status | Overlay? | Meaning |
|--------|----------|---------|
| `draft` | No | Saved only; no demand |
| `confirmed` | Yes (sale) | Committed; remaining = full qty |
| `partial` | Yes (sale) | Some bill/purchase draws; leftover remains |
| `fulfilled` | No | Nothing left (or gate marked linked slip fulfilled) |
| `cancelled` | No | Hold released; unlinks dispatch |

`COMMITTED_STATUSES` = `confirmed` + `partial`.

`Booking.refresh_status_ids()` recomputes status after bill/purchase save or delete.

Migration `0037` renamed old `reserved` → `confirmed` and added `required_date`, category/rate snapshots.

---

## Stock overlay & position engine

Physical stock stays in `StockLedger`. Overlay lives in `core/booking_position.py`.

### Sale math (per product)

1. Collect open sale lines (`confirmed`/`partial`) with `remaining_qty > 0`.
2. Sort FIFO: `required_date` (nulls last) → `booking_date` → booking id → line id.
3. Allocate finished goods: fill from `on_hand` first; leftover → **to_manufacture**.
4. For manufacturing remainder, explode `BomLine` → raw demand; compare RM on-hand vs other sale holds + other FG manufacturing demand + purchase **incoming**.

Key figures:

- `committed` = sum of remaining sale qty  
- `available` = `max(0, on_hand − committed)`  
- `shortage_fg` = FG shortfall  
- Status labels: *Available from stock* / *Need production* / *Material required* / *Finished stock short*

**Over-commit is allowed.** Saving a confirmed sale does **not** refuse when qty > available. Shortage is shown on form/detail/list; it does not block create. (Older docs that mention HTTP 409 + `shortfalls` are outdated.)

Purchase bookings never add to the sale reserved map; their remainder feeds `incoming_map()`.

---

## Create flow (UI + API)

### Office UI

- Entry: Dashboard **Book order**, Transactions → Bookings, `/booking/new/`, toolbar **BK**, product list shortcut.
- Template: `booking_form.html` — party lookup, kind radios, delivery date, lines, live FG/RM panels.
- JS calls:
  - `GET /api/booking/default-rate/?product_id=&qty=&required_date=` — quote + position
  - `POST /api/booking/` — create (`status`: `confirmed` or `draft`)
- Buttons: **Confirm booking** vs **Save draft**. Shortage does not block save.

### `Booking.create_reserved(...)`

1. Validate party type vs kind; parse lines (`product_id`, `qty`, `rate`, optional `rate_calc.inputs`).
2. `select_for_update` products (ordered by pk).
3. Quote each product via `costing.booking_quote` (position + default rate).
4. Rate resolution: posted rate if > 0; else rate-engine eval; else quote `default_rate`.  
   Default preference in quote: **rate-engine** if category has rate formula, else `product.sale_rate`. Unit cost / WAC stay on payload for display.
5. Persist header + lines with snapshots; set `reserved_at` when confirmed.

### APIs (session + CSRF; `IsAuthenticated`)

| Method | Path | Role |
|--------|------|------|
| GET | `/api/booking/default-rate/` | Stock position + rates for one product |
| POST | `/api/booking/` | Create draft or confirmed |
| GET/POST | `/api/booking/<id>/` or `.../reserve/` | Retrieve / confirm draft (idempotent) |
| GET | `/api/booking/standing/?party_id=&kind=` | Remaining lines for bill/purchase picker |

Access grant: feature key `bookings` (`core/access.py`).

---

## Downstream paths

### 1. Sale → Dispatch → Gate

1. Detail action **Create dispatch** (`POST /booking/<id>/dispatch/`) → `Booking.to_dispatch()`.
2. Only sale + committed; copies **remaining** qty to new `Dispatch` lines; links `booking.dispatch`.
3. Hold **stays** until gate. Gate (`Dispatch` stock-out) calls `Booking.fulfill_for_dispatch(dispatch)` → status `fulfilled`.
4. If dispatch cancelled: `unlink_cancelled_dispatch` clears link; committed booking keeps overlay.

Physical stock-out happens once at gate (normal dispatch ledger), not at booking create.

### 2. Sale → Bill draw

Bill lines may set `booking_line`. On save:

- `Booking.validate_draws` — same party/kind, not draft/cancelled, product match, qty ≤ remaining.
- Draws reduce remaining; `refresh_status_ids` → `partial` / `fulfilled`.

Picker data: `/api/booking/standing/?kind=sale`.

### 3. Purchase → Purchase voucher draw

Same pattern with `PurchaseLine.booking_line` and `kind=purchase`. Draws shrink “incoming” remaining.

### 4. Cancel

`cancel_booking()`: not allowed if fulfilled; sets `cancelled`, clears `dispatch`. Overlay gone.

Confirm draft: office `POST /booking/<id>/confirm/` or API reserve POST.

---

## Screens & reports

| Screen | URL name | Role |
|--------|----------|------|
| List | `booking-list` | Filters: date, status, kind, party, category, goods type, due dates, shortage-only |
| New | `booking-new` | Create form |
| Detail | `booking-detail` | Lines + FIFO alloc + RM shortage + insights |
| Print | `booking-print` | “Booking Summary” / “Order Summary” |
| Material board | `material-dashboard` | Per-SKU: on-hand, reserved, available, incoming, shortage, dependents, linked bookings |
| Booking ledger | `report-booking-ledger` | Line movement / standing (+ CSV) |
| Booking P&L | `report-booking-pnl` | Booked rate vs billed sold rate (via linked dispatch bill) |

CLI: `manage.py booking_profit_loss` (sample cron: `scripts/cron/booking_profit_loss.cron`).

Dashboard shows open committed bookings count.

---

## Mobile

Under `/api/mobile/…` (access-gated):

- List / detail bookings  
- Dispatch from booking  
- Confirm / cancel actions  

Same domain rules as office (`mobile_ops.py`).

---

## Rate & costing notes

- **Quote** (`costing.booking_quote`): merges `booking_position.product_state` with unit cost, WAC, rate-engine, sale rate, optional rate sheet.
- **P&L** (`costing.booking_pnl_rows`): for each booking line in range (non-cancelled), find bill via linked dispatch; compare `booked_rate` vs matching bill line `net_rate`; margin unit/total.

---

## Mental model (one paragraph)

User books a customer or supplier commitment with locked rates. Confirmed **sale** lines reserve demand without moving ledger stock; the position engine shows whether FG covers the order or production/RM is needed, and allows booking past physical stock. Fulfillment happens by billing against the line, and/or converting to a dispatch that clears the hold at gate. Confirmed **purchase** lines track expected inbound qty for the material board. Drafts and cancels never affect available stock.

---

## Key source files

| Area | File |
|------|------|
| Models / create / dispatch / draws | `core/models.py` (`Booking`, `BookingLine`, bill/purchase FKs) |
| Overlay / FIFO / BOM / dashboard | `core/booking_position.py` |
| Quote + P&L | `core/costing.py` |
| REST | `core/api.py` |
| Office views | `core/views.py` (`booking_*`, `report_booking_*`, `material_dashboard`) |
| Routes | `stockflow/urls.py` |
| Form UI | `core/templates/core/booking_*.html` |
| Access | `core/access.py` (`bookings`, `report.booking_pnl`) |
| Tests | `core/tests.py` (`BookingReserveTests`, …), `core/tests_mobile.py` |
| Migrations | `0028` create, `0032` bill/purchase link, `0037` commitment statuses |

---

## Caveats vs older docs

`Readme_files/CONTEXT.md` still describes hard refuse on insufficient stock (409 + shortfalls). Current behaviour: **over-commit allowed**; position/shortage is advisory on UI. Prefer this report (and model docstring) for accurate behaviour.
