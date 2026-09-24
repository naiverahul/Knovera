# Bill line picks a booking

**Status:** planning only.
**Replaces:** the automatic split / replay engine. Do not build that.

The office chooses the booking. The booking's own rate is what the bill line uses. Same idea as the party-wise booking ledger: each booking is `qty @ ₹rate`, then bills reduce it, and qty left is what remains on that booking.

---

## What the user does

On a bill line, after the customer and product are picked, a dropdown lists **every open booking** for that customer and product:

`BK26090012 · 12/09/2026 · 120.000 kg left @ ₹820.00`

Columns, same facts as the ledger row:

- booking no and date
- qty left on **that** booking (booked − already billed)
- rate on **that** booking (`BookingLine.booked_rate` or `BookingMaterial.rate`)

**Default:** the FIFO lot that still has qty left. Same order as the party ledger: `required_date` (blank last), then `booking_date`, then `booking_no`. The first row with qty left is selected. The line rate fills from that booking. The user can change the dropdown to any other open booking.

**No engine.** Nothing walks later bills. Nothing splits 200 kg into 120 + 80 by itself. Nothing rewrites old invoices when a booking is inserted or its rate is edited.

---

## Rate stays on the booking

The line rate is the **selected booking's current rate**. Not the last bill rate. Not the product master rate. Not an average.

| User action | Line rate |
|---|---|
| Dropdown stays on the default FIFO leftover | that booking's rate |
| User picks a different booking | that booking's rate, immediately |
| User clears the booking | typed mill rate (spot, not tied to a booking) |
| Someone later edits the booking rate | **new** bills that pick it get the new rate. Already saved bill lines stay as saved until someone edits that bill and picks the booking again |

Saved bill lines store `booking_line` plus the rate copied from the booking at save time. The ledger then shows that bill under that booking and the qty left after it, which is what the party-wise report already does.

---

## Qty

The line qty cannot be more than **the chosen booking's** qty left.

If the user needs 200 kg and the chosen booking has 120 left:

1. Line 1: pick that booking, qty 120, rate is the booking rate.
2. Line 2: pick the next booking in the dropdown (or leave it blank and type a rate).

The dropdown is how they split. The software does not split for them.

Qty left in the list updates as lines are added on this bill, so the same booking cannot be used twice past its remainder.

---

## Dropdown contents

One option per open lot (finished-good booking line, or raw-material / copper lot on a customer booking):

- booking id (hidden value = `booking_line` or material lot id)
- label: `booking_no · date · qty left · ₹rate`
- disabled or hidden when qty left is 0

Empty option at the bottom: "No booking — use typed rate".

Default selection = first option with qty left in FIFO order. If none, the empty option.

Standing box that today shows only the first copper lot goes away. This dropdown is the list.

---

## What save checks

- If a booking is selected: party matches, booking is confirmed or partial, product matches, qty ≤ that booking's remaining (excluding this bill when editing).
- Line rate must equal that booking's rate at save. If the booking rate changed while the form was open, reject and tell them to re-pick so the new rate is on the line.
- If no booking is selected: no remaining-qty cap. Rate is whatever was typed.
- After save, `refresh_status` and the booking ledger pick up the draw the same way they do today.

Do not call a replay. Do not touch other bills.

---

## Out of scope

- Auto-splitting one qty across bookings
- Rewriting older bills when a booking date, qty, or rate changes
- GST / IRN handling
- Purchase voucher (same dropdown later, not this pass)

---

## Build

1. **API:** standing list already returns lots with `remaining` and `booked_rate`. Sort it with the ledger FIFO order (`required_date`, `booking_date`, `booking_no`). Return every open lot, not only the first.
2. **Bill form:** dropdown on the line. Default = first FIFO leftover. Changing it sets qty max and rate from that option. Add a second line to use another booking.
3. **Save:** keep `validate_draws` for the selected booking only. Drop the "cannot bill more than all leftover copper" block that rejects the whole invoice. Cap only the line that has a booking selected.
4. **Tests:** default option is the earliest open lot; picking a later booking uses that booking's rate, not the FIFO one; qty above that booking's left is rejected; a second line can take the rest from another booking; editing a booking rate does not change an already saved bill.
