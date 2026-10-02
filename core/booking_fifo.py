"""Single FIFO engine for customer raw-material bookings.

Tight averaging: every non-draft, non-cancelled booking lot enters the
queue first (oldest booking date first). Every invoice then draws the
oldest remaining lot — even when the bill is dated before that booking.
Ledger, bill-form balances, and standing lots all run this walk.
"""

from collections import defaultdict, deque
from decimal import Decimal

from .models import Bill, Booking, BookingMaterial, CustomerMaterialUsage

ZERO = Decimal("0")
QTY = Decimal("0.001")
RATE = Decimal("0.01")


def _q(n, places):
    return (n or ZERO).quantize(places)


def _snap(qty, last_rate, lots):
    leftover_qty = ZERO
    leftover_value = ZERO
    for lot in lots:
        leftover_qty += lot[0]
        leftover_value += lot[0] * lot[1]
    if leftover_qty:
        avg = leftover_value / leftover_qty
    else:
        avg = last_rate or ZERO
    last_qty = ZERO
    if last_rate is not None and lots:
        for lot in reversed(lots):
            lot_qty, rate = lot[0], lot[1]
            if rate == last_rate:
                last_qty += lot_qty
            else:
                break
    fifo_rate, fifo_qty = _fifo_head(lots)
    return {
        "remaining": _q(qty, QTY),
        "average_rate": _q(avg, RATE),
        "last_rate": _q(last_rate or ZERO, RATE),
        "last_qty": _q(last_qty, QTY),
        "fifo_rate": _q(fifo_rate, RATE),
        "fifo_qty": _q(fifo_qty, QTY),
    }


def _apply_book(rec, lots, qty, rate, day, booking_id, booking_no):
    rec["qty"] += qty
    rec["value"] += qty * rate
    if lots and lots[-1][1] == rate and lots[-1][3] == booking_id:
        lots[-1][0] += qty
    else:
        lots.append([qty, rate, day, booking_id, booking_no])


def _apply_use(rec, lots, qty):
    avg = rec["value"] / rec["qty"] if rec["qty"] else ZERO
    rec["qty"] += -qty
    rec["value"] += (-qty) * avg
    need = qty
    allocations = []
    while need > 0 and lots:
        take = lots[0][0] if lots[0][0] < need else need
        lots[0][0] -= take
        need -= take
        allocations.append({
            "booking_id": lots[0][3],
            "booking_no": lots[0][4],
            "qty": take,
        })
        if lots[0][0] == 0:
            lots.popleft()
    return allocations


def _load_materials(party_id=None, product_id=None, exclude_booking_id=None):
    mat = (
        BookingMaterial.objects.exclude(
            booking__status=Booking.Status.DRAFT,
        )
        .select_related("booking__party", "product__unit")
        .order_by("booking__booking_date", "booking__created_at", "pk")
    )
    if party_id:
        mat = mat.filter(booking__party_id=party_id)
    if product_id:
        mat = mat.filter(product_id=product_id)
    if exclude_booking_id:
        mat = mat.exclude(booking_id=exclude_booking_id)
    return list(mat)


def _load_usages(party_id=None, product_id=None, exclude_bill_id=None):
    use = (
        CustomerMaterialUsage.objects.filter(
            bill_line__bill__doc_type=Bill.DocType.INVOICE,
        )
        .select_related("bill_line__bill__party", "product__unit")
        .order_by("bill_line__bill__bill_date", "bill_line__bill__created_at", "pk")
    )
    if party_id:
        use = use.filter(bill_line__bill__party_id=party_id)
    if product_id:
        use = use.filter(product_id=product_id)
    if exclude_bill_id:
        use = use.exclude(bill_line__bill_id=exclude_bill_id)
    return list(use)


def _stmt_key(booking_id, prod_id):
    return (booking_id, prod_id)


def _add_draw(stmt, *, bill_id, doc, date, qty, remaining):
    qty = _q(qty, QTY)
    remaining = _q(remaining, QTY)
    for draw in stmt["draws"]:
        if draw["bill_id"] == bill_id:
            draw["qty"] += qty
            draw["remaining"] = remaining
            return
    stmt["draws"].append({
        "kind": "bill",
        "bill_id": bill_id,
        "doc": doc,
        "date": date,
        "qty": qty,
        "remaining": remaining,
    })


def _fifo_head(lots):
    """Oldest leftover layer; consecutive same-rate lots are pooled."""
    if not lots:
        return ZERO, ZERO
    rate = lots[0][1]
    qty = ZERO
    for lot in lots:
        if lot[1] != rate:
            break
        qty += lot[0]
    return rate, qty


def walk(
    party_id=None, product_id=None, date_from=None, date_to=None,
    *, exclude_bill_id=None, exclude_booking_id=None, cap=300,
):
    """Yield party/product groups with booking statements and leftover lots."""
    materials = _load_materials(party_id, product_id, exclude_booking_id)
    usages = _load_usages(party_id, product_id, exclude_bill_id)

    books = defaultdict(list)
    uses = defaultdict(list)
    last_rates = {}
    names = {}
    parties = {}
    for row in materials:
        pid = row.product_id
        last_rates[(row.booking.party_id, pid)] = row.rate
        names[pid] = row.product
        parties[row.booking.party_id] = row.booking.party
        if row.booking.status == Booking.Status.CANCELLED:
            continue
        books[(row.booking.party_id, pid)].append(row)
    for row in usages:
        bill = row.bill_line.bill
        names[row.product_id] = row.product
        parties[bill.party_id] = bill.party
        uses[(bill.party_id, row.product_id)].append(row)

    keys = sorted(set(books) | set(uses), key=lambda k: (
        (parties[k[0]].name.lower() if k[0] in parties else ""),
        (names[k[1]].name.lower() if k[1] in names else ""),
        k,
    ))

    out = []
    for key in keys:
        party_pk, prod_id = key
        rec = {"qty": ZERO, "value": ZERO}
        lots = deque()
        last_rate = last_rates.get(key)
        statements = {}
        leftovers = {}
        openings = None

        for row in books[key]:
            day = row.booking.booking_date
            after = date_to is not None and day > date_to
            if after:
                continue
            before = date_from is not None and day < date_from
            _apply_book(
                rec, lots, row.qty, row.rate, day,
                row.booking_id, row.booking.booking_no,
            )
            last_rate = row.rate
            sk = _stmt_key(row.booking_id, prod_id)
            stmt = statements.get(sk)
            if stmt is None:
                stmt = {
                    "booking_id": row.booking_id,
                    "doc": row.booking.booking_no,
                    "date": day,
                    "qty": ZERO,
                    "rate": _q(row.rate, RATE),
                    "remaining": ZERO,
                    "draws": [],
                    "party": row.booking.party,
                    "product": row.product,
                    "material_id": row.pk,
                    "notes": row.booking.notes,
                    "visible": False,
                }
                statements[sk] = stmt
            stmt["qty"] += row.qty
            stmt["rate"] = _q(row.rate, RATE)
            leftovers[sk] = leftovers.get(sk, ZERO) + row.qty
            stmt["remaining"] = _q(leftovers[sk], QTY)
            stmt["qty"] = _q(stmt["qty"], QTY)
            if not before:
                stmt["visible"] = True
            if before:
                openings = {
                    "party": row.booking.party,
                    "product": row.product,
                    **_snap(rec["qty"], last_rate, lots),
                }

        for row in uses[key]:
            bill = row.bill_line.bill
            day = bill.bill_date
            after = date_to is not None and day > date_to
            if after:
                continue
            before = date_from is not None and day < date_from
            allocations = _apply_use(rec, lots, row.qty)
            for alloc in allocations:
                sk = _stmt_key(alloc["booking_id"], prod_id)
                left = leftovers.get(sk, ZERO) - alloc["qty"]
                leftovers[sk] = left
                stmt = statements.get(sk)
                if stmt is None:
                    continue
                stmt["remaining"] = _q(left, QTY)
                if not before:
                    stmt["visible"] = True
                    _add_draw(
                        stmt,
                        bill_id=bill.pk,
                        doc=bill.bill_no,
                        date=day,
                        qty=alloc["qty"],
                        remaining=left,
                    )
            if before:
                openings = {
                    "party": bill.party,
                    "product": row.product,
                    **_snap(rec["qty"], last_rate, lots),
                }

        snap = _snap(rec["qty"], last_rate, lots)
        for stmt in statements.values():
            stmt["drawn"] = _q(stmt["qty"] - stmt["remaining"], QTY)
        stmts = [s for s in statements.values() if s["visible"]]
        stmts.sort(key=lambda s: (s["date"], s["doc"], s["booking_id"]))
        party = (
            (stmts[0]["party"] if stmts else None)
            or (openings["party"] if openings else None)
            or parties.get(party_pk)
        )
        product = (
            (stmts[0]["product"] if stmts else None)
            or (openings["product"] if openings else None)
            or names.get(prod_id)
        )
        if party is None or product is None:
            continue
        out.append({
            "party": party,
            "product": product,
            "opening": openings,
            "statements": stmts,
            "closing": snap,
            "lots": list(lots),
            "last_rate": last_rate or ZERO,
        })
    return out if cap is None else out[:cap]


def material_position_by_booking(party_id) -> dict:
    """booking_id → copper remaining and drawn, from the same FIFO walk as the bill."""
    groups = walk(party_id=party_id, cap=None)
    pos = {}
    for group in groups:
        for stmt in group["statements"]:
            rec = pos.setdefault(stmt["booking_id"], {"remaining": ZERO, "drawn": ZERO})
            rec["remaining"] += stmt["remaining"]
            rec["drawn"] += stmt["drawn"]
    return pos


def material_balances(
    party_id, product_ids=None, *, exclude_bill_id=None, exclude_booking_id=None,
):
    wanted = set(product_ids or [])
    groups = walk(
        party_id=party_id,
        product_id=next(iter(wanted)) if len(wanted) == 1 else None,
        exclude_bill_id=exclude_bill_id,
        exclude_booking_id=exclude_booking_id,
    )
    if wanted and len(wanted) != 1:
        groups = [g for g in groups if g["product"].pk in wanted]

    zero = ZERO
    out = {}
    seen = set()
    for g in groups:
        pid = g["product"].pk
        seen.add(pid)
        product = g["product"]
        fifo_rate, fifo_qty = _fifo_head(g["lots"])
        out[pid] = {
            "product_id": pid,
            "name": product.name,
            "code": product.code,
            "unit": product.unit.code if product.unit_id else "",
            "remaining": g["closing"]["remaining"],
            "average_rate": g["closing"]["average_rate"],
            "last_rate": g["closing"]["last_rate"],
            "fifo_rate": _q(fifo_rate, RATE),
            "fifo_qty": _q(fifo_qty, QTY),
        }

    materials = _load_materials(party_id, None, exclude_booking_id)
    for row in materials:
        pid = row.product_id
        if wanted and pid not in wanted:
            continue
        if pid in seen:
            continue
        product = row.product
        out[pid] = {
            "product_id": pid,
            "name": product.name,
            "code": product.code,
            "unit": product.unit.code if product.unit_id else "",
            "remaining": _q(zero, QTY),
            "average_rate": _q(row.rate, RATE),
            "last_rate": _q(row.rate, RATE),
            "fifo_rate": _q(zero, RATE),
            "fifo_qty": _q(zero, QTY),
        }
        seen.add(pid)

    if wanted:
        from .models import Product
        for pid in wanted:
            if pid in out:
                continue
            product = Product.objects.filter(pk=pid).select_related("unit").first()
            out[pid] = {
                "product_id": pid,
                "name": product.name if product else "",
                "code": product.code if product else "",
                "unit": product.unit.code if product and product.unit_id else "",
                "remaining": _q(zero, QTY),
                "average_rate": _q(zero, RATE),
                "last_rate": _q(zero, RATE),
                "fifo_rate": _q(zero, RATE),
                "fifo_qty": _q(zero, QTY),
            }
    return out


def remaining_lots(party_id, *, exclude_bill_id=None):
    groups = walk(party_id=party_id, exclude_bill_id=exclude_bill_id)
    lots = []
    for g in groups:
        leftover = {lot[3]: lot[0] for lot in g["lots"]}
        for stmt in g["statements"]:
            rem = leftover.get(stmt["booking_id"]) or ZERO
            if rem <= 0:
                continue
            product = g["product"]
            lots.append({
                "id": stmt.get("material_id"),
                "source": "material",
                "booking_id": stmt["booking_id"],
                "booking_no": stmt["doc"],
                "booking_date": stmt["date"],
                "notes": stmt.get("notes") or "",
                "product_id": product.pk,
                "code": product.code,
                "name": product.name,
                "qty": stmt["qty"],
                "drawn": stmt["qty"] - rem,
                "remaining": rem,
                "booked_rate": stmt["rate"],
            })
    lots.sort(key=lambda r: (r["booking_date"], r["booking_no"], r["id"] or 0))
    return lots
