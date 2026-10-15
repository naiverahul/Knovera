"""Customer raw-material booking reports: party-wise, product-wise, age.

One FIFO engine: ``booking_fifo.walk``. Ledger, balances, and standing lots
all consume the same leftover lots.
"""

from collections import defaultdict
from decimal import Decimal

from . import booking_fifo
from .ar_reports import aging_labels, bucket_index
from .models import Booking, BookingLine, BookingMaterial, Product, Purchase, prefetch_booking_draws

ZERO = Decimal("0")
QTY = Decimal("0.001")


def _q(n, places):
    return (n or ZERO).quantize(places)


def _walk(party_id=None, product_id=None, date_from=None, date_to=None):
    return booking_fifo.walk(party_id, product_id, date_from, date_to)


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
            for lot in g["lots"]:
                qty, day = lot[0], lot[2]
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
            for lot in g["lots"]:
                qty, day = lot[0], lot[2]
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


def supplier_booked_products():
    ids = BookingLine.objects.filter(
        booking__kind=Booking.Kind.PURCHASE,
    ).exclude(
        booking__status__in=[Booking.Status.DRAFT, Booking.Status.CANCELLED],
    ).values_list("product_id", flat=True).distinct()
    return list(
        Product.objects.filter(pk__in=ids, is_active=True)
        .select_related("unit")
        .order_by("name")
    )


def _merge_purchase_draw(draws, *, purchase_id, doc, date, qty, remaining, kind="purchase"):
    qty = _q(qty, QTY)
    remaining = _q(remaining, QTY)
    for draw in draws:
        if draw["purchase_id"] == purchase_id:
            draw["qty"] += qty
            draw["remaining"] = remaining
            return
    draws.append({
        "kind": kind,
        "purchase_id": purchase_id,
        "bill_id": None,
        "doc": doc,
        "date": date,
        "qty": qty,
        "remaining": remaining,
    })


def _fifo_open(lots):
    """Oldest leftover supplier lot. Consecutive same-rate lots pool."""
    rate = None
    qty = ZERO
    for left, lot_rate in lots:
        if left <= 0:
            continue
        if rate is None:
            rate = lot_rate
            qty = left
        elif lot_rate == rate:
            qty += left
        else:
            break
    return _q(rate or ZERO, Decimal("0.01")), _q(qty, QTY)


def supplier_party_groups(date_from, date_to, *, party_id=None, product_id=None):
    """Supplier PO ledger. Same shape as the customer party-wise booking report.

    Each purchase-order line is a lot (qty @ booked rate). Purchase invoices
    linked to that line draw it. A debit note against a purchase gives qty
    back (negative draw). Left matches the open qty on the purchase voucher.
    """
    qs = (
        BookingLine.objects.filter(booking__kind=Booking.Kind.PURCHASE)
        .exclude(booking__status__in=[Booking.Status.DRAFT, Booking.Status.CANCELLED])
        .select_related("booking__party", "product__unit")
        .prefetch_related(*prefetch_booking_draws("purchase_draws"))
        .order_by("booking__booking_date", "booking__created_at", "pk")
    )
    if party_id:
        qs = qs.filter(booking__party_id=party_id)
    if product_id:
        qs = qs.filter(product_id=product_id)

    grouped = {}
    order = []
    for line in qs:
        day = line.booking.booking_date
        if date_to is not None and day > date_to:
            continue
        key = (line.booking.party_id, line.product_id)
        if key not in grouped:
            grouped[key] = {
                "party": line.booking.party,
                "product": line.product,
                "statements": [],
                "lots": [],
            }
            order.append(key)
        bucket = grouped[key]
        before = date_from is not None and day < date_from
        counted = []
        for draw in line.purchase_draws.all():
            purchase = draw.purchase
            returned = (
                purchase.doc_type == Purchase.DocType.DEBIT_NOTE
                and purchase.against_purchase_id
            )
            if purchase.doc_type in Purchase.BOOKING_FREE_TYPES and not returned:
                continue
            pday = purchase.purchase_date
            if date_to is not None and pday > date_to:
                continue
            counted.append((pday, purchase.pk, draw))
        counted.sort(key=lambda item: (item[0], item[1]))
        taken = ZERO
        draws = []
        visible = not before
        running = line.qty
        for pday, _pid, draw in counted:
            purchase = draw.purchase
            debit = purchase.doc_type == Purchase.DocType.DEBIT_NOTE
            qty = -(draw.qty or ZERO) if debit else (draw.qty or ZERO)
            taken += qty
            running -= qty
            if running < 0:
                running = ZERO
            if date_from is not None and pday < date_from:
                continue
            visible = True
            doc = (purchase.supplier_bill_no or "").strip() or purchase.purchase_no
            _merge_purchase_draw(
                draws,
                purchase_id=purchase.pk,
                doc=doc,
                date=pday,
                qty=qty,
                remaining=running,
                kind="debit" if debit else "purchase",
            )
        left = line.qty - taken
        if left < 0:
            left = ZERO
        left = _q(left, QTY)
        bucket["lots"].append((left, line.booked_rate))
        if not visible:
            continue
        bucket["statements"].append({
            "booking_id": line.booking_id,
            "doc": line.booking.booking_no,
            "date": day,
            "qty": _q(line.qty, QTY),
            "rate": _q(line.booked_rate, Decimal("0.01")),
            "drawn": _q(taken, QTY),
            "remaining": left,
            "draws": draws,
        })

    out = []
    for key in order:
        bucket = grouped[key]
        statements = bucket["statements"]
        statements.sort(key=lambda s: (s["date"], s["doc"], s["booking_id"]))
        remaining = _q(sum((left for left, _rate in bucket["lots"]), ZERO), QTY)
        fifo_rate, fifo_qty = _fifo_open(bucket["lots"])
        if not statements and remaining <= 0:
            continue
        out.append({
            "party": bucket["party"],
            "product": bucket["product"],
            "statements": statements,
            "closing": {
                "remaining": remaining,
                "fifo_rate": fifo_rate,
                "fifo_qty": fifo_qty,
            },
        })
    return out
