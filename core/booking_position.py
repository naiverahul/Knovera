"""Finished-goods / raw-material position for bookings.

Physical stock stays in StockLedger. This module is the overlay: remaining
confirmed/partial sale qty, FIFO allocation against on-hand, BomLine explode
only for the manufacturing remainder. Purchase-booking remainder is incoming.

ponytail: scans open booking lines per quote (O(n) open lines). Upgrade: cache
demand by product if the live book grows past a few thousand lines.
"""

from datetime import date
from decimal import Decimal

from django.db.models import F, Sum

ZERO = Decimal("0")
_Q4 = Decimal("0.0001")  # matches costing.average_raw_cost quantize


def _d(value) -> Decimal:
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def committed_statuses():
    from .models import Booking

    return (Booking.Status.CONFIRMED, Booking.Status.PARTIAL)


# ---------------------------------------------------------------- batch cache
#
# A list render positions many products. Without batching, product_state()
# fires per-SKU queries (FIFO rows, RM committed/incoming, avg cost, on-hand)
# once per product — O(products) fan-out. prime_batch() runs those lookups
# once, set-based, and stashes them on the per-render ``ctx`` dict. The
# accessors below read the batch when it covers the requested ids and fall
# back to the original per-product queries otherwise, so single-SKU callers
# (no ctx) keep byte-identical behaviour.


def prime_batch(products, exclude_booking_id=None, ctx=None) -> None:
    """Precompute the shared per-render position lookups for a set of products.

    Populates ``ctx['_batch']`` so :func:`product_state` / :func:`materials_for`
    reuse a handful of set-based queries instead of per-SKU fan-out. ``products``
    should have ``bom_lines`` prefetched so raw-material ids are gathered without
    extra queries. Safe no-op when ``ctx`` is None.
    """
    if ctx is None:
        return
    from .models import Product, RawMaterialPrice

    prods = list(products)
    fg_pids = {p.pk for p in prods}
    raw_ids = set()
    for p in prods:
        for bom in p.bom_lines.all():
            raw_ids.add(bom.raw_material_id)
    all_pids = fg_pids | raw_ids

    sale_by_pid = {}
    incoming = {}
    prod_map = {}
    stock = {}
    avg = {}
    if all_pids:
        pid_list = list(all_pids)
        for row in remaining_sale_rows(pid_list, exclude_booking_id):
            sale_by_pid.setdefault(row["product_id"], []).append(row)
        incoming = incoming_map(pid_list)
        prod_map = {
            p.pk: p
            for p in Product.objects.filter(pk__in=pid_list).select_related("unit")
        }
        stock = dict(
            Product.objects.filter(pk__in=pid_list).values_list("pk", "cached_stock")
        )
        agg_rows = (
            RawMaterialPrice.objects.filter(product_id__in=pid_list)
            .values("product_id")
            .annotate(amount=Sum(F("rate") * F("qty")), qty=Sum("qty"))
        )
        for r in agg_rows:
            qty = r["qty"] or ZERO
            if qty <= 0:
                continue
            avg[r["product_id"]] = (r["amount"] / qty).quantize(_Q4)

    ctx["_batch"] = {
        "exclude": exclude_booking_id,
        "pids": all_pids,
        "sale_by_pid": sale_by_pid,
        "incoming": incoming,
        "products": prod_map,
        "stock": stock,
        "avg": avg,
    }


def _batch(ctx):
    return ctx.get("_batch") if ctx is not None else None


def _stock_of(product, ctx=None) -> Decimal:
    """On-hand for a read render. Prefer the batched ``cached_stock`` column;
    otherwise the always-fresh ``cached_on_hand`` property (single-SKU path)."""
    batch = _batch(ctx)
    if batch is not None and product.pk in batch["pids"]:
        val = batch["stock"].get(product.pk)
        if val is not None:
            return val
    return product.cached_on_hand


def _sale_rows_for(pid, exclude_booking_id, ctx):
    batch = _batch(ctx)
    if (
        batch is not None
        and batch["exclude"] == exclude_booking_id
        and pid in batch["pids"]
    ):
        return list(batch["sale_by_pid"].get(pid, []))
    return remaining_sale_rows([pid], exclude_booking_id)


def _committed_for(pids, exclude_booking_id, ctx) -> dict:
    batch = _batch(ctx)
    if (
        batch is not None
        and batch["exclude"] == exclude_booking_id
        and set(pids) <= batch["pids"]
    ):
        return {
            pid: sum((r["remaining"] for r in batch["sale_by_pid"].get(pid, [])), ZERO)
            for pid in pids
        }
    return committed_map(pids, exclude_booking_id)


def _incoming_for(pids, ctx) -> dict:
    batch = _batch(ctx)
    if batch is not None and set(pids) <= batch["pids"]:
        return {pid: batch["incoming"].get(pid, ZERO) for pid in pids}
    return incoming_map(pids)


def _products_for(pids, ctx) -> dict:
    batch = _batch(ctx)
    if batch is not None and set(pids) <= batch["pids"]:
        return {pid: batch["products"][pid] for pid in pids if pid in batch["products"]}
    from .models import Product

    return {
        p.pk: p
        for p in Product.objects.filter(pk__in=pids).select_related("unit")
    }


def _avg_cost_for(raw, ctx) -> Decimal:
    batch = _batch(ctx)
    if batch is not None and raw.pk in batch["pids"]:
        return batch["avg"].get(raw.pk, ZERO)
    from .costing import average_raw_cost

    return average_raw_cost(raw)


def _sort_key(row):
    rd = row.get("required_date")
    bd = row.get("booking_date")
    return (
        rd is None,
        rd or date.min,
        bd or date.min,
        row.get("booking_id") or 10**18,
        row.get("line_id") or 0,
    )


def remaining_sale_rows(product_ids, exclude_booking_id=None):
    """Open sale remaining qty per line, FIFO order (delivery, then booking date)."""
    from .models import Booking, BookingLine, prefetch_booking_draws

    pids = [p for p in product_ids if p]
    if not pids:
        return []
    qs = (
        BookingLine.objects.filter(
            product_id__in=pids,
            booking__kind=Booking.Kind.SALE,
            booking__mode=Booking.Mode.CUST_FG,
            booking__status__in=committed_statuses(),
        )
        .exclude(booking_id=exclude_booking_id or 0)
        .select_related("booking", "booking__party", "product")
        .prefetch_related(*prefetch_booking_draws("bill_draws", "purchase_draws"))
        .order_by(
            F("booking__required_date").asc(nulls_last=True),
            "booking__booking_date",
            "booking_id",
            "id",
        )
    )
    rows = []
    for ln in qs:
        rem = ln.remaining_qty()
        if rem <= 0:
            continue
        rows.append({
            "line_id": ln.pk,
            "booking_id": ln.booking_id,
            "booking_no": ln.booking.booking_no,
            "party": ln.booking.party.name,
            "required_date": ln.booking.required_date,
            "booking_date": ln.booking.booking_date,
            "product_id": ln.product_id,
            "remaining": rem,
        })
    rows.sort(key=_sort_key)
    return rows


def committed_map(product_ids, exclude_booking_id=None) -> dict:
    out = {}
    for row in remaining_sale_rows(product_ids, exclude_booking_id):
        pid = row["product_id"]
        out[pid] = out.get(pid, ZERO) + row["remaining"]
    return out


def incoming_map(product_ids) -> dict:
    """Remaining qty on confirmed/partial purchase bookings."""
    from .models import Booking, BookingLine, prefetch_booking_draws

    pids = [p for p in product_ids if p]
    if not pids:
        return {}
    qs = (
        BookingLine.objects.filter(
            product_id__in=pids,
            booking__kind=Booking.Kind.PURCHASE,
            booking__status__in=committed_statuses(),
        )
        .select_related("booking")
        .prefetch_related(*prefetch_booking_draws("bill_draws", "purchase_draws"))
    )
    out = {}
    for ln in qs:
        rem = ln.remaining_qty()
        if rem > 0:
            out[ln.product_id] = out.get(ln.product_id, ZERO) + rem
    return out


def allocate(on_hand, rows) -> list:
    left = on_hand if on_hand > ZERO else ZERO
    out = []
    for row in rows:
        rem = row["remaining"]
        take = rem if rem < left else left
        left -= take
        out.append({**row, "from_stock": take, "to_manufacture": rem - take})
    return out


def manufacturing_demand(exclude_booking_id=None, ctx=None) -> dict:
    """Raw product_id → qty required to make FG not covered by existing FG stock.

    ``ctx`` is an optional per-render cache dict. When passed, the (expensive,
    full-book) result is memoized by ``exclude_booking_id`` so a list render that
    positions many products scans the open book once, not once per product.
    """
    if ctx is not None:
        cache = ctx.setdefault("_mfg_demand", {})
        if exclude_booking_id in cache:
            return cache[exclude_booking_id]
    from .models import BookingLine, BomLine

    pids = list(
        BookingLine.objects.filter(
            booking__kind="sale",
            booking__mode="cust_fg",
            booking__status__in=committed_statuses(),
        )
        .exclude(booking_id=exclude_booking_id or 0)
        .values_list("product_id", flat=True)
        .distinct()
    )
    if not pids:
        if ctx is not None:
            ctx.setdefault("_mfg_demand", {})[exclude_booking_id] = {}
        return {}
    from .models import Product

    products = {
        p.pk: p
        for p in Product.objects.filter(pk__in=pids).select_related("unit")
        .prefetch_related("bom_lines")
    }
    boms = {}
    for line in BomLine.objects.filter(finished_product_id__in=pids).select_related("raw_material"):
        boms.setdefault(line.finished_product_id, []).append(line)

    demand = {}
    by_product = {}
    for row in remaining_sale_rows(pids, exclude_booking_id):
        by_product.setdefault(row["product_id"], []).append(row)

    for pid, rows in by_product.items():
        product = products.get(pid)
        if product is None:
            continue
        recipe = boms.get(pid) or []
        if not recipe:
            continue
        # ``products`` were just bulk-fetched, so the ``cached_stock`` column is
        # already loaded — use it instead of re-querying via cached_on_hand.
        on_hand = product.cached_stock if product.cached_stock is not None else product.cached_on_hand
        for alloc in allocate(on_hand, rows):
            mfg = alloc["to_manufacture"]
            if mfg <= 0:
                continue
            for bom in recipe:
                demand[bom.raw_material_id] = (
                    demand.get(bom.raw_material_id, ZERO) + bom.qty_per_unit * mfg
                )
    if ctx is not None:
        ctx.setdefault("_mfg_demand", {})[exclude_booking_id] = demand
    return demand


def _rate_sheet(product):
    if not product.category_id:
        return None
    from . import rate_engine

    cat = product.category
    if cat is None:
        return None
    try:
        return rate_engine.full_eval(cat, product=product)
    except rate_engine.RateEngineError:
        return None


def materials_for(product, to_manufacture, exclude_booking_id=None, ctx=None) -> list:
    # Reuse prefetched bom_lines when the caller primed them; otherwise pull
    # the recipe (with its raw + unit) in one query.
    prefetched = getattr(product, "_prefetched_objects_cache", None)
    if prefetched is not None and "bom_lines" in prefetched:
        recipe = list(product.bom_lines.all())
    else:
        recipe = list(product.bom_lines.select_related("raw_material", "raw_material__unit"))
    if not recipe:
        return []
    raw_ids = [b.raw_material_id for b in recipe]
    others_mfg = manufacturing_demand(exclude_booking_id, ctx=ctx)
    sale_on_raw = _committed_for(raw_ids, exclude_booking_id, ctx)
    incoming = _incoming_for(raw_ids, ctx)
    raws = _products_for(raw_ids, ctx)
    rows = []
    for bom in recipe:
        raw = raws.get(bom.raw_material_id) or bom.raw_material
        required = bom.qty_per_unit * to_manufacture
        physical = _stock_of(raw, ctx)
        reserved_others = sale_on_raw.get(raw.pk, ZERO) + others_mfg.get(raw.pk, ZERO)
        available = physical - reserved_others
        if available < ZERO:
            available = ZERO
        inc = incoming.get(raw.pk, ZERO)
        projected = available + inc
        shortage = required - projected
        if shortage < ZERO:
            shortage = ZERO
        rows.append({
            "product_id": raw.pk,
            "code": raw.code,
            "name": raw.name,
            "unit": raw.unit.code if raw.unit_id else "NOS",
            "qty_per_unit": bom.qty_per_unit,
            "required": required,
            "on_hand": physical,
            "reserved": reserved_others,
            "available": available,
            "incoming": inc,
            "projected": projected,
            "shortage": shortage,
            "average_cost": _avg_cost_for(raw, ctx),
        })
    return rows


def product_state(
    product,
    extra_qty=ZERO,
    extra_required_date=None,
    extra_booking_date=None,
    exclude_booking_id=None,
    ctx=None,
) -> dict:
    """Physical / committed / FIFO allocation / RM panel for one SKU.

    ``extra_qty`` is a not-yet-saved sale line (booking form preview).
    It is inserted into FIFO using ``extra_required_date`` when set.
    ``ctx`` is an optional per-render cache (see ``manufacturing_demand``).
    """
    extra_qty = _d(extra_qty)
    on_hand = _stock_of(product, ctx)
    rows = _sale_rows_for(product.pk, exclude_booking_id, ctx)
    extra = None
    if extra_qty > 0:
        extra = {
            "line_id": 0,
            "booking_id": 0,
            "booking_no": "(this booking)",
            "party": "",
            "required_date": extra_required_date,
            "booking_date": extra_booking_date or date.today(),
            "product_id": product.pk,
            "remaining": extra_qty,
        }
        rows = list(rows) + [extra]
        rows.sort(key=_sort_key)

    allocated = allocate(on_hand, rows)
    by_line = {a["line_id"]: a for a in allocated if a["line_id"]}
    this = next((a for a in allocated if a["line_id"] == 0), None)

    committed = sum((r["remaining"] for r in allocated), ZERO)
    reserved_physical = committed if committed < on_hand else (on_hand if on_hand > ZERO else ZERO)
    available = on_hand - committed
    if available < ZERO:
        available = ZERO
    shortage_fg = committed - on_hand
    if shortage_fg < ZERO:
        shortage_fg = ZERO

    this_from = this["from_stock"] if this else ZERO
    this_mfg = this["to_manufacture"] if this else ZERO
    materials = materials_for(product, this_mfg, exclude_booking_id, ctx=ctx)
    rm_shortage = sum((m["shortage"] for m in materials), ZERO)
    needs_material = this_mfg > 0 or rm_shortage > 0 or shortage_fg > 0

    if this_mfg > 0 and rm_shortage > 0:
        status_label = "Material required"
    elif this_mfg > 0:
        status_label = "Need production"
    elif shortage_fg > 0:
        status_label = "Finished stock short"
    else:
        status_label = "Available from stock"

    unit = product.unit.code if product.unit_id else "NOS"
    cat = product.category if product.category_id else None
    insights = _insights(product, on_hand, committed, materials, allocated, unit)

    return {
        "product_id": product.pk,
        "code": product.code,
        "name": product.name,
        "unit": unit,
        "on_hand": on_hand,
        "committed": committed,
        "reserved": reserved_physical,
        "available": available,
        "shortage_fg": shortage_fg,
        "from_stock": this_from,
        "to_manufacture": this_mfg,
        "materials": materials,
        "rm_shortage": rm_shortage,
        "needs_material": needs_material,
        "status_label": status_label,
        "allocations": allocated,
        "by_line": by_line,
        "insights": insights,
        "category_id": product.category_id,
        "category": cat.name if cat is not None else "",
        "goods_type": (cat.goods_type or "") if cat is not None else "",
        "incoming": _incoming_for([product.pk], ctx).get(product.pk, ZERO),
    }


def material_dashboard(product) -> dict:
    """RM (or any SKU) board: stock, demand from FG bookings, incoming, dependents."""
    from .costing import average_raw_cost
    from .models import BomLine

    state = product_state(product)
    demand = manufacturing_demand().get(product.pk, ZERO)
    sale_committed = committed_map([product.pk]).get(product.pk, ZERO)
    reserved = sale_committed + demand
    physical = product.cached_on_hand
    available = physical - reserved
    if available < ZERO:
        available = ZERO
    incoming = incoming_map([product.pk]).get(product.pk, ZERO)
    projected = available + incoming
    required = demand
    shortage = required - projected
    if shortage < ZERO:
        shortage = ZERO

    dependents = []
    for bom in BomLine.objects.filter(raw_material=product).select_related(
        "finished_product", "finished_product__unit",
    ):
        fg = bom.finished_product
        fg_state = product_state(fg)
        dependents.append({
            "product_id": fg.pk,
            "code": fg.code,
            "name": fg.name,
            "unit": fg.unit.code if fg.unit_id else "NOS",
            "qty_per_unit": bom.qty_per_unit,
            "committed": fg_state["committed"],
            "to_manufacture": sum(
                (a["to_manufacture"] for a in fg_state["allocations"]), ZERO,
            ),
            "shortage_fg": fg_state["shortage_fg"],
        })

    bookings = [
        a for a in state["allocations"]
        if a["remaining"] > 0
    ]
    # Also FG bookings that explode onto this raw.
    from .models import Product

    fg_ids = [d["product_id"] for d in dependents]
    extra_bookings = []
    if fg_ids:
        for pid in fg_ids:
            fg = Product.objects.filter(pk=pid).select_related("unit").first()
            if fg is None:
                continue
            for a in product_state(fg)["allocations"]:
                if a["to_manufacture"] > 0:
                    extra_bookings.append({**a, "finished_code": fg.code, "finished_name": fg.name})

    avg = average_raw_cost(product)
    value = (physical * avg) if avg else ZERO
    unit = state["unit"]
    insights = [
        f"{physical} {unit} {product.name} currently in stock.",
        f"{reserved} {unit} is reserved (sale holds + manufacturing requirement).",
    ]
    if shortage > 0:
        insights.append(
            f"{shortage} {unit} additional {product.name} may be required for confirmed orders."
        )
    if avg:
        insights.append(
            f"Current {product.name} weighted average purchase cost is ₹{avg}/{unit}."
        )
    if required > 0:
        insights.append(
            f"Confirmed bookings represent {required} {unit} of {product.name} requirement."
        )

    return {
        **state,
        "mfg_required": required,
        "sale_committed": sale_committed,
        "reserved_total": reserved,
        "available_total": available,
        "incoming": incoming,
        "projected": projected,
        "shortage": shortage,
        "average_cost": avg,
        "inventory_value": value,
        "dependents": dependents,
        "demand_bookings": extra_bookings,
        "sale_bookings": bookings,
        "insights": insights,
    }


def _insights(product, on_hand, committed, materials, allocated, unit) -> list:
    name = product.name
    lines = [f"{on_hand} {unit} {name} currently in stock."]
    if committed > 0:
        lines.append(f"{committed} {unit} is already committed to confirmed bookings.")
    for mat in materials:
        if mat["shortage"] > 0:
            lines.append(
                f"{mat['shortage']} {mat['unit']} additional {mat['name']} "
                f"may be required for confirmed orders."
            )
        if mat["average_cost"]:
            lines.append(
                f"Current {mat['name']} weighted average purchase cost is "
                f"₹{mat['average_cost']}/{mat['unit']}."
            )
        if mat["required"] > 0:
            lines.append(
                f"This booking represents {mat['required']} {mat['unit']} of "
                f"{mat['name']} requirement."
            )
    for a in allocated:
        if a["to_manufacture"] > 0 and a.get("required_date") and a.get("booking_no"):
            lines.append(
                f"{a['booking_no']} requires additional material before "
                f"{a['required_date']}."
            )
    if committed > on_hand:
        lines.append(
            f"Existing {name} stock may not be sufficient for upcoming confirmed orders."
        )
    return lines


def jsonable(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items() if k != "by_line"}
    if isinstance(obj, list):
        return [jsonable(x) for x in obj]
    return obj
