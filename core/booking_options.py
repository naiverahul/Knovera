"""Which open bookings a voucher line may draw — feeds the per-line Booking column.

One rule table, used by ``GET /api/booking/options/`` and by the tests:

Sale voucher (customer bookings)
    * copper     -- customers book COPPER ROD (stage ``raw``, metal copper).
                    A BARE wire line (stage ``bare``) lists those rod lots; they
                    are drawn by weight (kg) through the existing FIFO engine.
    * compound   -- booked as the finished PVC compound itself (stage
                    ``compound``): the line lists bookings of that same product.
    * finished   -- lists ONLY bookings of that finished product. Never rod lots.
    * any other  -- bookings of the same product only (a raw rod billed as rod
                    also sees its own rod lots).
Purchase voucher (supplier bookings = purchase orders)
    * the supplier's open PO lines for that same product.

Options are ordered oldest booking first (FIFO); the first is the default pick.
"""

from decimal import Decimal

from django.db.models import F

from .models import Booking, Product

ZERO = Decimal("0")


def _metals_match(wire: Product, rod: Product) -> bool:
    """Blank metal on either side is a wildcard (legacy products carry none)."""
    return not wire.metal or not rod.metal or wire.metal == rod.metal


def lot_applies(product: Product, kind: str, source: str, lot_product: Product) -> bool:
    """Can a voucher line for ``product`` draw this standing lot?"""
    if lot_product.pk == product.pk:
        return True
    if kind != Booking.Kind.SALE or source != "material":
        return False
    return (
        product.stage == Product.Stage.BARE
        and lot_product.stage == Product.Stage.RAW
        and _metals_match(product, lot_product)
    )


def options_for(
    party_id, kind, product, *, exclude_bill_id=None, exclude_purchase_id=None, mode="", exclude_mode="",
) -> list[dict]:
    """Open, applicable bookings for one party + product, oldest first."""
    if not party_id or product is None:
        return []
    rows = Booking.standing_for(
        party_id, kind,
        exclude_bill_id=exclude_bill_id, exclude_purchase_id=exclude_purchase_id,
    )
    lot_ids = {ln["product_id"] for row in rows for ln in row["lines"]}
    products = {
        p.pk: p for p in Product.objects.filter(pk__in=lot_ids).select_related("unit")
    }
    out = []
    for row in rows:
        if (mode and row.get("mode") != mode) or (exclude_mode and row.get("mode") == exclude_mode):
            continue
        for ln in row["lines"]:
            lot_product = products.get(ln["product_id"])
            source = ln.get("source") or "line"
            if lot_product is None or not lot_applies(product, kind, source, lot_product):
                continue
            if (ln["remaining"] or ZERO) <= 0:
                continue
            out.append({
                "key": f"{'mat' if source == 'material' else 'line'}:{ln['id']}",
                "source": source,
                "id": ln["id"],
                "booking_id": row["id"],
                "booking_no": row["booking_no"],
                "mode": row.get("mode", ""),
                "date": row["booking_date"],
                "product_id": ln["product_id"],
                "product_code": lot_product.code,
                "product_name": lot_product.name,
                "unit": lot_product.unit.code if lot_product.unit_id else "",
                "qty": ln["qty"],
                "remaining": ln["remaining"],
                "rate": ln["booked_rate"],
            })
    out.sort(key=lambda o: (o["date"], o["booking_no"], o["id"]))
    return out


# ---------------------------------------------------------------- labels

def line_labels(voucher, kind) -> dict:
    """{line pk (str): booking no} for the Booking column of a saved voucher.

    A linked line shows its booking. A BARE wire line that drew copper rod
    shows the rod bookings the FIFO walk charged to this bill.
    """
    out = {}
    lines = list(
        voucher.lines.select_related("booking_line__booking", "product")
    )
    for ln in lines:
        if ln.booking_line_id:
            out[str(ln.pk)] = ln.booking_line.booking.booking_no
    if kind != Booking.Kind.SALE:
        return out
    bare = [
        ln for ln in lines
        if not ln.booking_line_id and ln.product_id
        and ln.product.stage == Product.Stage.BARE
    ]
    if not bare:
        return out
    from .booking_fifo import walk
    from .models import CustomerMaterialUsage

    drew = set(
        CustomerMaterialUsage.objects.filter(bill_line__in=bare)
        .exclude(product_id=F("bill_line__product_id"))
        .values_list("bill_line_id", flat=True)
    )
    if not drew:
        return out
    nos = []
    for group in walk(party_id=voucher.party_id, cap=None):
        for stmt in group["statements"]:
            if any(d["bill_id"] == voucher.pk for d in stmt["draws"]):
                nos.append((stmt["date"], stmt["doc"]))
    label = ", ".join(no for _d, no in sorted(set(nos))) or "Copper FIFO"
    for ln in bare:
        if ln.pk in drew:
            out[str(ln.pk)] = label
    return out


# ---------------------------------------------------------------- rate audit

def _fmt(n) -> str:
    return f"{Decimal(str(n)):.2f}"


def log_rate_overrides(voucher, kind, *, copper_notes=None) -> int:
    """Light audit: a line priced off its booking at a different rate.

    There is no earlier override mechanism in this app, so this reuses the
    in-app notification feed (``notify.push``, "dispatch / gate / bill"
    alerts). Linked lines are compared server-side (line rate vs the booking
    line's booked rate). Copper-rod draws have no line link, so the form posts
    ``copper_notes`` = [{product, booking_no, booked_rate, rate}] for those.
    Repeat saves of the same voucher do not repeat an identical alert.
    """
    from django.urls import reverse

    from .models import AppNotification
    from .notify import push

    sale = kind == Booking.Kind.SALE
    entity = "bill" if sale else "purchase"
    number = voucher.bill_no if sale else voucher.purchase_no
    link = reverse("bill-edit" if sale else "purchase-edit", args=[voucher.pk])
    items = []
    for ln in voucher.lines.select_related("booking_line__booking", "product"):
        bl = ln.booking_line
        if bl is None or ln.rate is None:
            continue
        if abs(Decimal(ln.rate) - Decimal(bl.booked_rate)) >= Decimal("0.005"):
            items.append((ln.product.code if ln.product_id else "line", bl.booking.booking_no,
                          bl.booked_rate, ln.rate))
    for note in copper_notes or []:
        try:
            booked, rate = Decimal(str(note["booked_rate"])), Decimal(str(note["rate"]))
        except Exception:
            continue
        if abs(rate - booked) >= Decimal("0.005"):
            items.append((str(note.get("product") or "")[:30],
                          str(note.get("booking_no") or "")[:30], booked, rate))
    sent = 0
    for code, booking_no, booked, rate in items:
        title = f"Booking rate changed: {number}"
        message = (
            f"{code}: billed at {_fmt(rate)} instead of booked {_fmt(booked)} "
            f"({booking_no})."
        )
        if AppNotification.objects.filter(
            entity_type=entity, entity_id=str(voucher.pk), action="RATE_OVERRIDE",
            title=title, message=message,
        ).exists():
            continue
        push("dispatch", title, message, "default", link=link,
             entity_type=entity, entity_id=str(voucher.pk), action="RATE_OVERRIDE")
        sent += 1
    return sent
