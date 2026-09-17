"""Customer raw-material booking reports: party-wise, product-wise, age.

Running remaining uses the same weighted-average + FIFO lots as
``Booking.customer_material_balances``. Last booked qty is remaining in the
newest rate layer after each booking or bill draw.
"""

from collections import defaultdict, deque
from decimal import Decimal
from heapq import merge

from .ar_reports import aging_labels, bucket_index
from .models import Bill, Booking, BookingMaterial, CustomerMaterialUsage, Product

ZERO = Decimal("0")
QTY = Decimal("0.001")
RATE = Decimal("0.01")


def _q(n, places):
    return (n or ZERO).quantize(places)


def _snap(qty, value, last_rate, lots):
    avg = (value / qty) if qty else (last_rate or ZERO)
    last_qty = ZERO
    if last_rate is not None and lots:
        for lot_qty, rate, _day in reversed(lots):
            if rate == last_rate:
                last_qty += lot_qty
            else:
                break
    return {
        "remaining": _q(qty, QTY),
        "average_rate": _q(avg, RATE),
        "last_rate": _q(last_rate or ZERO, RATE),
        "last_qty": _q(last_qty, QTY),
    }


def _apply_book(rec, lots, deficit, qty, rate, day):
    if rec["qty"] <= 0:
        rec["qty"] += qty
        rec["value"] = rec["qty"] * rate
    else:
        rec["qty"] += qty
        rec["value"] += qty * rate
    add = qty
    owed = deficit[0]
    if owed:
        take = add if add < owed else owed
        add -= take
        deficit[0] = owed - take
    if add > 0:
        if lots and lots[-1][1] == rate:
            lots[-1][0] += add
        else:
            lots.append([add, rate, day])


def _apply_use(rec, lots, deficit, qty):
    avg = rec["value"] / rec["qty"] if rec["qty"] else ZERO
    rec["qty"] += -qty
    rec["value"] += (-qty) * avg
    need = qty
    while need > 0 and lots:
        take = lots[0][0] if lots[0][0] < need else need
        lots[0][0] -= take
        need -= take
        if lots[0][0] == 0:
            lots.popleft()
    if need:
        deficit[0] += need


def _events(party_id=None, product_id=None):
    mat = (
        BookingMaterial.objects.exclude(
            booking__status__in=[Booking.Status.DRAFT, Booking.Status.CANCELLED],
        )
        .select_related("booking__party", "product__unit")
        .order_by("booking__booking_date", "booking__created_at", "pk")
    )
    use = (
        CustomerMaterialUsage.objects.filter(
            bill_line__bill__doc_type=Bill.DocType.INVOICE,
        )
        .select_related("bill_line__bill__party", "product__unit")
        .order_by("bill_line__bill__bill_date", "bill_line__bill__created_at", "pk")
    )
    if party_id:
        mat = mat.filter(booking__party_id=party_id)
        use = use.filter(bill_line__bill__party_id=party_id)
    if product_id:
        mat = mat.filter(product_id=product_id)
        use = use.filter(product_id=product_id)

    book_events = []
    for row in mat:
        book_events.append((
            row.booking.booking_date, row.booking.created_at, 0, row.pk,
            row.booking.party_id, row.product_id, row.qty, row.rate,
            {
                "kind": "booking",
                "party": row.booking.party,
                "product": row.product,
                "doc": row.booking.booking_no,
                "booking_id": row.booking_id,
                "bill_id": None,
                "qty_in": row.qty,
                "qty_out": ZERO,
                "rate": row.rate,
            },
        ))
    use_events = []
    for row in use:
        bill = row.bill_line.bill
        use_events.append((
            bill.bill_date, bill.created_at, 1, row.pk,
            bill.party_id, row.product_id, row.qty, ZERO,
            {
                "kind": "bill",
                "party": bill.party,
                "product": row.product,
                "doc": bill.bill_no,
                "booking_id": None,
                "bill_id": bill.pk,
                "qty_in": ZERO,
                "qty_out": row.qty,
                "rate": ZERO,
            },
        ))
    return merge(book_events, use_events)


def _walk(party_id=None, product_id=None, date_from=None, date_to=None):
    """Yield (key, opening_or_None, in-range rows, closing snap, lots)."""
    state = {}
    grouped = defaultdict(list)
    openings = {}
    for day, _created, kind, _pk, pid, prod_id, qty, rate, meta in _events(
        party_id, product_id,
    ):
        key = (pid, prod_id)
        rec, lots, last_rate, deficit = state.setdefault(
            key,
            [{"qty": ZERO, "value": ZERO}, deque(), None, [ZERO]],
        )
        before = date_from is not None and day < date_from
        after = date_to is not None and day > date_to
        if after:
            continue
        if kind == 0:
            _apply_book(rec, lots, deficit, qty, rate, day)
            last_rate = rate
            state[key][2] = last_rate
        else:
            _apply_use(rec, lots, deficit, qty)
        snap = _snap(rec["qty"], rec["value"], last_rate, lots)
        if before:
            openings[key] = {
                "party": meta["party"],
                "product": meta["product"],
                **snap,
            }
            continue
        grouped[key].append({
            "date": day,
            **meta,
            **snap,
        })

    out = []
    for key, (rec, lots, last_rate, _deficit) in state.items():
        snap = _snap(rec["qty"], rec["value"], last_rate, lots)
        rows = grouped.get(key) or []
        opening = openings.get(key)
        party = (rows[0]["party"] if rows else None) or (opening["party"] if opening else None)
        product = (
            (rows[0]["product"] if rows else None)
            or (opening["product"] if opening else None)
        )
        if party is None or product is None:
            continue
        out.append({
            "party": party,
            "product": product,
            "opening": opening,
            "rows": rows,
            "closing": snap,
            "lots": list(lots),
        })
    out.sort(key=lambda g: (g["party"].name.lower(), g["product"].name.lower()))
    return out[:300]


def party_groups(date_from, date_to, *, party_id=None, product_id=None):
    return _walk(party_id, product_id, date_from, date_to)


def product_groups(date_from, date_to, *, party_id=None, product_id=None):
    groups = _walk(party_id, product_id, date_from, date_to)
    by_prod = defaultdict(list)
    for g in groups:
        by_prod[g["product"].pk].append(g)
    out = []
    for items in by_prod.values():
        remaining = sum((g["closing"]["remaining"] for g in items), ZERO)
        out.append({
            "product": items[0]["product"],
            "parties": items,
            "remaining": remaining.quantize(QTY),
        })
    out.sort(key=lambda r: r["product"].name.lower())
    return out


def age_rows(as_of, buckets, *, party_id=None, product_id=None, summary=False):
    groups = _walk(party_id, product_id, date_from=None, date_to=as_of)
    labels = aging_labels(buckets)
    n = len(buckets) + 1

    def empty_cells():
        return [ZERO] * n

    if summary:
        by_party = {}
        for g in groups:
            rec = by_party.setdefault(g["party"].pk, {
                "party": g["party"],
                "cells": empty_cells(),
                "total": ZERO,
            })
            for qty, _rate, day in g["lots"]:
                i = bucket_index((as_of - day).days, buckets)
                rec["cells"][i] += qty
                rec["total"] += qty
        rows = []
        for rec in by_party.values():
            rec["cells"] = [_q(c, QTY) for c in rec["cells"]]
            rec["total"] = _q(rec["total"], QTY)
            rows.append(rec)
        rows.sort(key=lambda r: r["party"].name.lower())
    else:
        rows = []
        for g in groups:
            cells = empty_cells()
            total = ZERO
            for qty, _rate, day in g["lots"]:
                i = bucket_index((as_of - day).days, buckets)
                cells[i] += qty
                total += qty
            rows.append({
                "party": g["party"],
                "product": g["product"],
                "cells": [_q(c, QTY) for c in cells],
                "total": _q(total, QTY),
                "average_rate": g["closing"]["average_rate"],
                "last_rate": g["closing"]["last_rate"],
                "last_qty": g["closing"]["last_qty"],
            })
    tot_cells = [sum((r["cells"][i] for r in rows), ZERO) for i in range(n)]
    tot_all = sum((r["total"] for r in rows), ZERO)
    return labels, rows, [_q(c, QTY) for c in tot_cells], _q(tot_all, QTY)


def booked_products():
    ids = BookingMaterial.objects.exclude(
        booking__status__in=[Booking.Status.DRAFT, Booking.Status.CANCELLED],
    ).values_list("product_id", flat=True).distinct()
    return list(
        Product.objects.filter(pk__in=ids, is_active=True)
        .select_related("unit")
        .order_by("name")
    )
