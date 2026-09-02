"""Purchase-price history → weighted average cost and BOM roll-up.

A finished product's selling rate is compared to ``unit_cost``:
BOM products use Σ(raw average × qty_per_unit); others use their own
purchase-price average (resale / raw sold as-is).
"""

from decimal import Decimal

from django.db.models import F, Sum
from django.utils import timezone

Q4 = Decimal("0.0001")
ZERO = Decimal("0")


def average_raw_cost(product, as_of=None, date_from=None) -> Decimal:
    """Weighted average of ``RawMaterialPrice`` rows: Σ(rate × qty) / Σ(qty)."""
    qs = product.price_history.all()
    if as_of is not None:
        qs = qs.filter(effective_from__lte=as_of)
    if date_from is not None:
        qs = qs.filter(effective_from__gte=date_from)
    agg = qs.aggregate(amount=Sum(F("rate") * F("qty")), qty=Sum("qty"))
    qty = agg["qty"] or ZERO
    if qty <= 0:
        return ZERO
    return (agg["amount"] / qty).quantize(Q4)


def bom_unit_cost(product, as_of=None) -> Decimal:
    lines = list(product.bom_lines.select_related("raw_material"))
    if not lines:
        return ZERO
    total = ZERO
    for line in lines:
        total += average_raw_cost(line.raw_material, as_of) * line.qty_per_unit
    return total.quantize(Q4)


def unit_cost(product, as_of=None) -> Decimal:
    """Cost to compare with a customer rate. BOM roll-up, else own average."""
    bom = bom_unit_cost(product, as_of)
    if bom:
        return bom
    return average_raw_cost(product, as_of)


def latest_purchase_rate(product):
    row = product.price_history.order_by("-effective_from", "-id").first()
    return row.rate if row else None


def record_from_purchase_line(line) -> None:
    """Upsert the price-book row for one purchase voucher line.

    Voucher is source of truth: correcting qty/rate on the purchase updates
    that row. Market/opening rows (no purchase_line) stay append-only.
    """
    from .models import RawMaterialPrice

    if not line.pk or not line.product_id:
        return
    qty = line.qty or ZERO
    if qty <= 0:
        return
    purchase = line.purchase
    RawMaterialPrice.objects.update_or_create(
        purchase_line=line,
        defaults={
            "product_id": line.product_id,
            "effective_from": purchase.purchase_date or timezone.localdate(),
            "qty": qty,
            "rate": line.rate or ZERO,
            "source": RawMaterialPrice.Source.PURCHASE,
            "note": f"Purchase {purchase.purchase_no}",
        },
    )


def unit_costs_for(products, as_of=None) -> dict:
    """product.pk → unit_cost. Caller should prefetch bom_lines + price_history."""
    return {p.pk: unit_cost(p, as_of) for p in products}


def rate_engine_rate(product):
    """Bill-formula rate for a categorised product, or None."""
    if not product.category_id:
        return None
    from . import rate_engine

    payload = rate_engine.full_eval(product.category, product=product)
    raw = payload.get("rate")
    if raw is None:
        return None
    return Decimal(str(raw)).quantize(Decimal("0.01"))


def booking_quote(product, reserved_override=None) -> dict:
    """Default booking rate + available stock for one product.

    Default rate = unit cost (BOM / purchase avg) if set, else rate-engine,
    else product sale_rate. ``reserved_override`` skips a second reserved-qty
    query when the caller already locked those rows.
    """
    on_hand = product.on_hand
    reserved = reserved_override if reserved_override is not None else product.reserved_qty()
    avg = average_raw_cost(product)
    uc = unit_cost(product)
    engine = rate_engine_rate(product)
    if uc > ZERO:
        default = uc.quantize(Decimal("0.01"))
    elif engine is not None:
        default = engine
    else:
        default = (product.sale_rate or ZERO).quantize(Decimal("0.01"))
    cat = product.category if product.category_id else None
    return {
        "product_id": product.pk,
        "code": product.code,
        "name": product.name,
        "unit": product.unit.code if product.unit_id else "NOS",
        "is_weight": bool(product.unit_id and product.unit.is_weight),
        "on_hand": on_hand,
        "reserved": reserved,
        "available": on_hand - reserved,
        "average_raw_cost": avg,
        "unit_cost": uc,
        "sale_rate": product.sale_rate or ZERO,
        "rate_engine": engine,
        "default_rate": default,
        "category_id": product.category_id,
        "category": cat.name if cat is not None else "",
        "goods_type": (cat.goods_type or "") if cat is not None else "",
    }


def booking_pnl_rows(date_from, date_to) -> list:
    """Booked rate vs sold rate for non-cancelled bookings in the date range."""
    from .models import Bill, Booking, BookingLine

    lines = list(
        BookingLine.objects.filter(
            booking__booking_date__range=(date_from, date_to),
        )
        .exclude(booking__status=Booking.Status.CANCELLED)
        .select_related("product__unit", "booking__party", "booking__dispatch")
        .order_by("booking__booking_date", "booking__booking_no", "id")
    )
    dispatch_ids = [ln.booking.dispatch_id for ln in lines if ln.booking.dispatch_id]
    bills = {
        b.dispatch_id: b
        for b in Bill.objects.filter(dispatch_id__in=dispatch_ids).prefetch_related("lines")
    }
    rows = []
    for ln in lines:
        bill = bills.get(ln.booking.dispatch_id) if ln.booking.dispatch_id else None
        sold = None
        bill_no = ""
        if bill:
            bill_no = bill.bill_no
            for bl in bill.lines.all():
                if bl.product_id == ln.product_id:
                    sold = bl.net_rate
                    break
        booked = ln.booked_rate or ZERO
        qty = ln.qty or ZERO
        margin_unit = (sold - booked).quantize(Decimal("0.01")) if sold is not None else None
        margin_total = (margin_unit * qty).quantize(Decimal("0.01")) if margin_unit is not None else None
        rows.append({
            "booking": ln.booking,
            "line": ln,
            "product": ln.product,
            "qty": qty,
            "booked_rate": booked,
            "sold_rate": sold,
            "bill_no": bill_no,
            "margin_unit": margin_unit,
            "margin_total": margin_total,
            "status": ln.booking.status,
        })
    return rows

