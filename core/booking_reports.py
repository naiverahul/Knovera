"""Customer raw-material booking reports: party-wise, product-wise, age.

One FIFO engine: ``booking_fifo.walk``. Ledger, balances, and standing lots
all consume the same leftover lots.
"""

from collections import defaultdict
from decimal import Decimal

from . import booking_fifo
from .ar_reports import aging_labels, bucket_index
from .models import Booking, BookingMaterial, Product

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
