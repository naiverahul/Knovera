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


MAX_BOM_DEPTH = 6  # chemicals -> compound -> bare wire -> insulated wire needs 3


def _component_cost(product, as_of, depth, seen) -> Decimal:
    """Purchase average if priced, else the component's own BOM roll-up.

    A made-in-house component (PVC compound, bare copper wire) has no purchase
    price. Its cost is what its own BOM costs. ``seen`` stops a cyclic BOM.
    """
    bought = average_raw_cost(product, as_of)
    if bought:
        return bought
    if depth >= MAX_BOM_DEPTH or product.pk in seen:
        return ZERO
    return _bom_cost(product, as_of, depth + 1, seen | {product.pk})


def _bom_cost(product, as_of, depth, seen) -> Decimal:
    lines = list(product.bom_lines.select_related("raw_material"))
    if not lines:
        return ZERO
    total = ZERO
    for line in lines:
        total += _component_cost(line.raw_material, as_of, depth, seen) * line.qty_per_unit
    return total.quantize(Q4)


def bom_unit_cost(product, as_of=None) -> Decimal:
    """BOM roll-up. Multi-stage: a component made in-house rolls up its own BOM."""
    return _bom_cost(product, as_of, 0, frozenset({product.pk}))


def unit_cost(product, as_of=None) -> Decimal:
    """Cost to compare with a customer rate. BOM roll-up, else own average."""
    bom = bom_unit_cost(product, as_of)
    if bom:
        return bom
    return average_raw_cost(product, as_of)


def latest_purchase_map(product_ids) -> dict:
    """product.pk → (rate, date). Equals ``latest_purchase`` per id.

    Invoice lines first (DISTINCT ON), then purchase-source price book, then any
    price-book row. Bounded queries, not one lookup per SKU.
    """
    from .models import Purchase, PurchaseLine, RawMaterialPrice

    ids = list(product_ids)
    if not ids:
        return {}
    out = {}
    for pid, rate, when in (
        PurchaseLine.objects.filter(
            product_id__in=ids,
            purchase__doc_type=Purchase.DocType.INVOICE,
        )
        .order_by("product_id", "-purchase__purchase_date", "-purchase_id", "-id")
        .distinct("product_id")
        .values_list("product_id", "rate", "purchase__purchase_date")
    ):
        out[pid] = (Decimal(rate).quantize(Q4), when)

    missing = [pid for pid in ids if pid not in out]
    if missing:
        for price in (
            RawMaterialPrice.objects.filter(product_id__in=missing, source="purchase")
            .order_by("product_id", "-effective_from", "-id")
            .distinct("product_id")
        ):
            out[price.product_id] = (price.rate, price.effective_from)
        still = [pid for pid in missing if pid not in out]
        if still:
            for price in (
                RawMaterialPrice.objects.filter(product_id__in=still)
                .order_by("product_id", "-effective_from", "-id")
                .distinct("product_id")
            ):
                out[price.product_id] = (price.rate, price.effective_from)
            for pid in still:
                out.setdefault(pid, (None, None))
    return out


def latest_purchase(product):
    """(rate, date) of the latest stock-in purchase invoice for this product.

    Purchase voucher lines are the source of truth. The price book can lag
    (missing row after a migrate, or a later-dated market quote) so last-buy
    must not be ``RawMaterialPrice`` ordered by ``effective_from`` alone.
    """
    if not getattr(product, "pk", None):
        return None, None
    return latest_purchase_map([product.pk]).get(product.pk, (None, None))


def latest_purchase_rate(product):
    """Unit rate of the latest stock-in purchase invoice for this product."""
    rate, _ = latest_purchase(product)
    return rate


def record_from_purchase_line(line) -> None:
    """Upsert the price-book row for one purchase voucher line.

    Voucher is source of truth: correcting qty/rate on the purchase updates
    that row. Market/opening rows (no purchase_line) stay append-only.
    """
    from .models import RawMaterialPrice

    if not line.pk or not line.product_id:
        return
    purchase = line.purchase
    if not purchase.posts_stock_in:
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


def average_raw_cost_map(product_ids, as_of=None, date_from=None) -> dict:
    """product.pk → weighted average cost, in one grouped query. Equals average_raw_cost."""
    from .models import RawMaterialPrice

    ids = list(product_ids)
    if not ids:
        return {}
    qs = RawMaterialPrice.objects.filter(product_id__in=ids)
    if as_of is not None:
        qs = qs.filter(effective_from__lte=as_of)
    if date_from is not None:
        qs = qs.filter(effective_from__gte=date_from)
    rows = qs.values("product_id").annotate(
        amount=Sum(F("rate") * F("qty")), qty=Sum("qty"),
    )
    out = {}
    for r in rows:
        qty = r["qty"] or ZERO
        out[r["product_id"]] = (r["amount"] / qty).quantize(Q4) if qty > 0 else ZERO
    return out


def bom_unit_cost_map(product_ids, as_of=None) -> dict:
    """finished product.pk → BOM roll-up cost. Equals bom_unit_cost, bulk.

    Loads each BOM level in one query, so a chain costs one query per level.
    """
    from collections import defaultdict

    from .models import BomLine

    ids = list(product_ids)
    if not ids:
        return {}
    lines_by_parent = defaultdict(list)
    avg_raw = {}
    frontier = set(ids)
    loaded = set()
    for _ in range(MAX_BOM_DEPTH + 1):
        frontier -= loaded
        if not frontier:
            break
        loaded |= frontier
        rows = BomLine.objects.filter(finished_product_id__in=frontier).values(
            "finished_product_id", "raw_material_id", "qty_per_unit",
        )
        child_ids = set()
        for ln in rows:
            lines_by_parent[ln["finished_product_id"]].append(ln)
            child_ids.add(ln["raw_material_id"])
        avg_raw.update(average_raw_cost_map(child_ids - set(avg_raw), as_of))
        # Only unpriced children can be made in-house, so only they expand.
        frontier = {c for c in child_ids if not avg_raw.get(c)}

    memo = {}

    def cost(pid, seen):
        if pid in memo:
            return memo[pid]
        total = ZERO
        for ln in lines_by_parent.get(pid, ()):
            rid = ln["raw_material_id"]
            unit = avg_raw.get(rid) or ZERO
            if not unit and rid not in seen and len(seen) < MAX_BOM_DEPTH:
                unit = cost(rid, seen | {rid})
            total += unit * ln["qty_per_unit"]
        memo[pid] = total.quantize(Q4)
        return memo[pid]

    out = {}
    for pid in ids:
        total = cost(pid, frozenset({pid}))
        if lines_by_parent.get(pid):
            out[pid] = total
    return out


def unit_costs_for(products, as_of=None) -> dict:
    """product.pk → unit_cost (BOM roll-up, else own average), in bounded queries."""
    ids = [p.pk for p in products]
    bom_map = bom_unit_cost_map(ids, as_of)
    avg_map = average_raw_cost_map(ids, as_of)
    return {pid: (bom_map.get(pid) or avg_map.get(pid, ZERO)) for pid in ids}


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


def booking_quote(product, reserved_override=None, qty=None, required_date=None) -> dict:
    """Default booking rate + available stock + material position for one product.

    Default rate = rate-engine if the category has an is_rate formula, else
    product sale_rate. Unit cost / WAC stay on the payload for exposure.
    ``reserved_override`` skips a second reserved-qty query when the caller
    already locked those rows.
    """
    from . import booking_position

    extra = Decimal(str(qty)) if qty not in (None, "") else ZERO
    if reserved_override is not None:
        on_hand = product.on_hand
        reserved = reserved_override
        available = on_hand - reserved
        if available < ZERO:
            available = ZERO
        pos = booking_position.product_state(
            product, extra_qty=extra, extra_required_date=required_date,
        )
        # Keep the locked reserved figure for the snapshot fields.
        pos = {**pos, "reserved": reserved, "available": available, "on_hand": on_hand}
    else:
        pos = booking_position.product_state(
            product, extra_qty=extra, extra_required_date=required_date,
        )
        on_hand = pos["on_hand"]
        reserved = pos["committed"]
        available = pos["available"]
    avg = average_raw_cost(product)
    uc = unit_cost(product)
    engine = rate_engine_rate(product)
    if engine is not None:
        default = engine
    else:
        default = (product.sale_rate or ZERO).quantize(Decimal("0.01"))
    cat = product.category if product.category_id else None
    sheet = None
    if product.category_id:
        from . import rate_engine

        try:
            sheet = rate_engine.full_eval(product.category, product=product)
        except rate_engine.RateEngineError:
            sheet = None
    return {
        **pos,
        "on_hand": on_hand,
        "reserved": reserved if reserved_override is not None else pos["committed"],
        "available": available,
        "average_raw_cost": avg,
        "unit_cost": uc,
        "sale_rate": product.sale_rate or ZERO,
        "is_weight": bool(product.unit_id and product.unit.is_weight),
        "rate_engine": engine,
        "default_rate": default,
        "rate_sheet": sheet,
        "category_id": product.category_id,
        "category": cat.name if cat is not None else "",
        "goods_type": product.effective_goods_type(),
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
        .order_by("booking__booking_date", "booking__booking_no", "id")[:300]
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

