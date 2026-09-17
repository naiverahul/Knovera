"""Factory material & stock control — period KPIs from the stock ledger.

Qty comes from ``StockLedger``. Values prefer voucher amounts (purchase /
dispatch / credit lines) and fall back to price-book / sale rate × qty.
Raw vs finished follows ``ProductCategory.goods_type``, then BOM / history.
"""

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable

from django.utils import timezone

from .costing import average_raw_cost, unit_cost
from .inr import indian_group, inr_compact
from .models import (
    Bill,
    BillLine,
    BomLine,
    CompanyProfile,
    Dispatch,
    DispatchLine,
    Product,
    ProductCategory,
    Purchase,
    PurchaseLine,
    StockLedger,
)
from .stock import StockQty
from .stock_reports import (
    _is_cancelled_stock_row,
    _latest_rates,
    _production_cancel_index,
    annotate_stock_doc_date,
    filter_stock_dates,
    stock_row_day,
)

ZERO = Decimal("0")
Q2 = Decimal("0.01")
Q3 = Decimal("0.001")
KG_PER_MT = Decimal("1000")
LEDGER_ROW_CAP = 300
RANGE_KEYS = ("today", "7d", "month", "last-month", "quarter", "fy")
RANGE_LABELS = {
    "today": "Today",
    "7d": "Last 7 Days",
    "month": "This Month",
    "last-month": "Last Month",
    "quarter": "Quarter",
    "fy": "Financial Year",
}
CHIP_LABELS = {
    "today": "Today",
    "7d": "7 Days",
    "month": "This Month",
    "last-month": "Last Month",
    "quarter": "Quarter",
    "fy": "Financial Year",
}
SCRAP_HINTS = ("scrap", "wastage", "waste")
CONS_HINTS = ("pack", "tape", "consumable", "consumables", "lube", "oil")
MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _q(n, places=Q2) -> Decimal:
    if not isinstance(n, Decimal):
        n = Decimal(str(n or 0))
    return n.quantize(places, rounding=ROUND_HALF_UP)


def qty_to_kg(product, qty: Decimal) -> Decimal:
    """Qty in product.unit → kilograms. 0 when the SKU has no weight mapping."""
    qty = qty if isinstance(qty, Decimal) else Decimal(str(qty or 0))
    unit = getattr(product, "unit", None)
    if unit is not None and getattr(unit, "is_weight", False):
        code = (unit.code or "").upper()
        if code in {"G", "GMS", "GM"}:
            return qty / Decimal("1000")
        if code in {"MT", "MTS", "TON", "TONNE"}:
            return qty * KG_PER_MT
        return qty
    uw = getattr(product, "unit_weight_kg", None)
    if uw:
        return qty * uw
    return ZERO


def kg_to_mt(kg: Decimal) -> Decimal:
    return _q(kg / KG_PER_MT, Q3)


def _clock_label(now=None) -> str:
    now = now or timezone.localtime()
    stamp = now.strftime("%I:%M %p").lstrip("0")
    if now.date() == timezone.localdate():
        return f"Last updated: Today, {stamp}"
    return f"Last updated: {now.strftime('%d %b %Y')}, {stamp}"


def _recon_card(title: str, specs: list, system_kg: Decimal) -> dict:
    """specs: (label, kg, op) where op is '', '+', or '−'."""
    formula = ZERO
    rows = []
    for label, kg, op in specs:
        rows.append({"label": label, "qty_mt": kg_to_mt(kg), "op": op})
        if op == "−":
            formula -= kg
        else:
            formula += kg
    adj = system_kg - formula
    if abs(adj) >= Decimal("0.0005"):
        rows.append({
            "label": "Other movements",
            "qty_mt": kg_to_mt(abs(adj)),
            "op": "+" if adj > 0 else "−",
        })
    ok = abs(adj) < Decimal("0.5")
    return {
        "title": title,
        "rows": rows,
        "closing_mt": kg_to_mt(system_kg),
        "system_mt": kg_to_mt(system_kg),
        "variance_mt": kg_to_mt(ZERO if ok else adj),
        "ok": ok,
    }


def fmt_qty(qty: Decimal, unit: str) -> str:
    q = _q(qty, Q3)
    if q == q.to_integral_value():
        body = indian_group(int(q), 0)
    else:
        body = indian_group(q, 3, strip=True)
    return f"{body} {unit}".strip()


def fmt_mt(kg: Decimal) -> str:
    return f"{indian_group(kg_to_mt(kg), 2)} MT"


def fmt_pct(n: Decimal | None, places=1) -> str:
    if n is None:
        return "—"
    return f"{_q(n, Decimal('0.1') if places == 1 else Q2):.{places}f}%"


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, monthrange(y, m)[1]))


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _month_end(d: date) -> date:
    return date(d.year, d.month, monthrange(d.year, d.month)[1])


def fy_start(today: date, fy_month: int = 4) -> date:
    month = fy_month if 1 <= fy_month <= 12 else 4
    year = today.year if today.month >= month else today.year - 1
    try:
        return date(year, month, 1)
    except ValueError:
        return date(year, 4, 1)


def parse_range(raw: str, today: date | None = None, fy_month: int = 4) -> tuple[date, date, str]:
    """Preset → (from, to, key). Unknown keys fall back to this month."""
    today = today or timezone.localdate()
    key = (raw or "month").strip() or "month"
    if key not in RANGE_KEYS:
        key = "month"
    if key == "today":
        return today, today, key
    if key == "7d":
        return today - timedelta(days=6), today, key
    if key == "last-month":
        prev = _add_months(_month_start(today), -1)
        return prev, _month_end(prev), key
    if key == "quarter":
        start = fy_start(today, fy_month)
        # Quarter index inside the FY (0–3).
        idx = ((today.year - start.year) * 12 + today.month - start.month) // 3
        q0 = _add_months(start, idx * 3)
        return q0, today, key
    if key == "fy":
        return fy_start(today, fy_month), today, key
    return _month_start(today), today, "month"


def previous_window(date_from: date, date_to: date) -> tuple[date, date]:
    span = (date_to - date_from).days + 1
    prev_to = date_from - timedelta(days=1)
    return prev_to - timedelta(days=span - 1), prev_to


def _is_reverse(note: str) -> bool:
    return (note or "").lstrip().lower().startswith("reverse")


def _name_bucket(name: str) -> str:
    key = (name or "").lower()
    if any(h in key for h in SCRAP_HINTS):
        return "scrap"
    if any(h in key for h in CONS_HINTS):
        return "cons"
    return ""


def classify_products(products: Iterable[Product]) -> dict[int, str]:
    """product.pk → rm | fg | cons | scrap."""
    products = list(products)
    ids = [p.pk for p in products]
    raw_ids = set(
        BomLine.objects.filter(raw_material_id__in=ids).values_list("raw_material_id", flat=True)
    )
    fg_ids = set(
        BomLine.objects.filter(finished_product_id__in=ids).values_list(
            "finished_product_id", flat=True
        )
    )
    produced = set(
        StockLedger.objects.filter(
            product_id__in=ids, reason=StockLedger.Reason.PRODUCTION,
        ).values_list("product_id", flat=True)
    )
    purchased = set(
        StockLedger.objects.filter(
            product_id__in=ids, reason=StockLedger.Reason.RAW_PURCHASE,
        ).values_list("product_id", flat=True)
    )
    out = {}
    for p in products:
        gt = ""
        if p.category_id:
            gt = p.category.goods_type or ""
        if gt == ProductCategory.GoodsType.RAW_MATERIAL:
            out[p.pk] = "rm"
            continue
        if gt == ProductCategory.GoodsType.FINISHED_GOODS:
            out[p.pk] = "fg"
            continue
        hinted = _name_bucket(p.name)
        if hinted:
            out[p.pk] = hinted
            continue
        if p.pk in raw_ids:
            out[p.pk] = "rm"
        elif p.pk in fg_ids or p.pk in produced:
            out[p.pk] = "fg"
        elif p.pk in purchased:
            out[p.pk] = "rm"
        else:
            out[p.pk] = "cons"
    return out


def _row_day(row) -> date:
    return stock_row_day(row)


def _avg_cost(product, as_of: date) -> Decimal:
    return average_raw_cost(product, as_of=as_of) or ZERO


def _unit_rate(product, as_of: date, latest: dict, bucket: str) -> Decimal:
    avg = _avg_cost(product, as_of)
    last = latest.get(product.pk) or ZERO
    sale = product.sale_rate or ZERO
    if bucket == "rm":
        return avg or last or sale
    cost = unit_cost(product, as_of=as_of) or ZERO
    return sale or cost or avg or last


def _voucher_purchase_value(product_ids, date_from, date_to, doc_types) -> Decimal:
    if not product_ids:
        return ZERO
    total = ZERO
    qs = (
        PurchaseLine.objects.filter(
            product_id__in=product_ids,
            purchase__purchase_date__range=(date_from, date_to),
            purchase__doc_type__in=doc_types,
        )
        .select_related("purchase")
    )
    for ln in qs.iterator(chunk_size=500):
        total += ln.amount or ZERO
    return _q(total)


def _voucher_dispatch_value(product_ids, date_from, date_to) -> Decimal:
    if not product_ids:
        return ZERO
    total = ZERO
    qs = DispatchLine.objects.filter(
        product_id__in=product_ids,
        dispatch__gated_at__date__range=(date_from, date_to),
    ).exclude(dispatch__status=Dispatch.Status.CANCELLED)
    for ln in qs.iterator(chunk_size=500):
        total += (ln.units or ZERO) * (ln.rate or ZERO)
    return _q(total)


def _voucher_credit_value(product_ids, date_from, date_to) -> Decimal:
    if not product_ids:
        return ZERO
    total = ZERO
    qs = BillLine.objects.filter(
        product_id__in=product_ids,
        bill__bill_date__range=(date_from, date_to),
        bill__doc_type=Bill.DocType.CREDIT_NOTE,
    )
    for ln in qs.iterator(chunk_size=500):
        total += (ln.units or ZERO) * (ln.rate or ZERO)
    return _q(total)


def _empty_reason():
    return defaultdict(lambda: ZERO)


def _collect(products, date_from: date, date_to: date):
    """Opening / period signed qty by reason / wastage / closing, in product units."""
    ids = [p.pk for p in products]
    opening = defaultdict(lambda: ZERO)
    period = defaultdict(_empty_reason)
    wastage = defaultdict(lambda: ZERO)
    if not ids:
        return opening, period, wastage, {}, False
    qs = annotate_stock_doc_date(
        filter_stock_dates(
            StockLedger.objects.filter(product_id__in=ids),
            date_to=date_to,
        )
    ).select_related(
        "product", "product__unit", "dispatch", "production_line__entry", "bill",
    ).order_by("-doc_date", "-id")[: LEDGER_ROW_CAP + 1]
    rows = list(qs)
    truncated = len(rows) > LEDGER_ROW_CAP
    if truncated:
        rows = rows[:LEDGER_ROW_CAP]
    phantom_ids = _production_cancel_index(ids)
    period_net = defaultdict(lambda: ZERO)
    for row in rows:
        q = StockQty.from_deltas(row.product, row.delta_units, row.delta_kg)
        if q == 0:
            continue
        if _is_cancelled_stock_row(row, phantom_ids):
            continue
        day = _row_day(row)
        pid = row.product_id
        if day < date_from:
            opening[pid] += q
            continue
        period_net[pid] += q
        period[pid][row.reason] += q
        if (
            row.reason == StockLedger.Reason.ADJUSTMENT
            and q < 0
            and not _is_reverse(row.note)
        ):
            wastage[pid] += -q
    closing = {}
    for p in products:
        closing[p.pk] = opening[p.pk] + period_net[p.pk]
    return opening, period, wastage, closing, truncated


def _pos(n: Decimal) -> Decimal:
    return n if n > 0 else ZERO


def _neg_abs(n: Decimal) -> Decimal:
    return -n if n < 0 else ZERO


def _sum_val(products, amounts: dict, rates: dict) -> Decimal:
    total = ZERO
    for p in products:
        total += amounts.get(p.pk, ZERO) * (rates.get(p.pk) or ZERO)
    return _q(total)


def _delta_pct(cur: Decimal, prev: Decimal) -> Decimal | None:
    if prev == 0:
        return None
    return _q((cur - prev) / abs(prev) * 100, Q2)


def _health_status(on_hand, threshold, days_cover, dispatch_pct, bucket):
    if on_hand < 0:
        return "Critical", "critical"
    if on_hand == 0:
        if bucket == "fg":
            return "Healthy", "ok"
        return "Critical", "critical"
    if days_cover is not None and days_cover < 3:
        return "Critical", "critical"
    if threshold > 0 and on_hand < threshold / 2:
        return "Critical", "critical"
    if days_cover is not None and days_cover < 8:
        return "Low Stock", "low"
    if threshold > 0 and on_hand < threshold:
        return "Low Stock", "low"
    if bucket == "fg" and dispatch_pct is not None and dispatch_pct < 30:
        return "Overstocked", "over"
    if bucket == "fg" and dispatch_pct is not None and dispatch_pct < 55:
        return "Slow Moving", "slow"
    if days_cover is not None and days_cover > 90:
        return "Overstocked", "over"
    return "Healthy", "ok"


def _month_labels(end: date, n=12) -> list[tuple[str, date, date]]:
    """Oldest → newest: (label, month_start, month_end clipped to ``end``)."""
    cur = _month_start(end)
    months = []
    for _ in range(n):
        months.append(cur)
        cur = _add_months(cur, -1)
    months.reverse()
    out = []
    for start in months:
        last = min(_month_end(start), end)
        out.append((MONTH_ABBR[start.month - 1], start, last))
    return out


def _monthly_series(products, buckets, end: date, n=12):
    """RM received/returned/consumed and FG produced/dispatched/returned, kg, 12 months."""
    labels_meta = _month_labels(end, n)
    start = labels_meta[0][1]
    ids = [p.pk for p in products]
    index = {m[1]: i for i, m in enumerate(labels_meta)}
    rm = {"received": [0.0] * n, "returned": [0.0] * n, "consumed": [0.0] * n}
    fg = {"produced": [0.0] * n, "dispatched": [0.0] * n, "returned": [0.0] * n}
    yield_in = [0.0] * n
    yield_out = [0.0] * n
    if not ids:
        return {
            "labels": [m[0] for m in labels_meta],
            "rm": rm, "fg": fg,
            "yield": [None] * n,
        }
    qs = filter_stock_dates(
        StockLedger.objects.filter(product_id__in=ids),
        date_from=start, date_to=end,
    ).select_related(
        "product", "product__unit", "dispatch", "production_line__entry", "bill",
    )
    pmap = {p.pk: p for p in products}
    phantom_ids = _production_cancel_index(ids)
    for row in qs.iterator(chunk_size=2000):
        day = _row_day(row)
        key = date(day.year, day.month, 1)
        i = index.get(key)
        if i is None:
            continue
        p = pmap.get(row.product_id)
        if p is None:
            continue
        if _is_cancelled_stock_row(row, phantom_ids):
            continue
        q = StockQty.from_deltas(p, row.delta_units, row.delta_kg)
        kg = float(qty_to_kg(p, q))
        b = buckets.get(p.pk)
        reason = row.reason
        if b == "rm":
            if reason == StockLedger.Reason.RAW_PURCHASE and kg > 0:
                rm["received"][i] += kg / 1000
            elif reason == StockLedger.Reason.PURCHASE_RETURN and kg < 0:
                rm["returned"][i] += (-kg) / 1000
            elif reason == StockLedger.Reason.RAW_CONSUMPTION and kg < 0:
                rm["consumed"][i] += (-kg) / 1000
                yield_in[i] += (-kg) / 1000
        elif b == "fg":
            if reason == StockLedger.Reason.PRODUCTION and kg > 0:
                fg["produced"][i] += kg / 1000
                yield_out[i] += kg / 1000
            elif reason == StockLedger.Reason.DISPATCH and kg < 0:
                fg["dispatched"][i] += (-kg) / 1000
            elif reason == StockLedger.Reason.SALES_RETURN and kg > 0:
                fg["returned"][i] += kg / 1000
    yield_pts = []
    for a, b in zip(yield_in, yield_out):
        if a > 0:
            yield_pts.append(round(b / a * 100, 2))
        else:
            yield_pts.append(None)
    return {
        "labels": [m[0] for m in labels_meta],
        "rm": rm, "fg": fg,
        "yield": yield_pts,
    }


def _insights(ctx) -> list[dict]:
    out = []
    waste = ctx["wastage"]
    if waste["bars"]:
        top = waste["bars"][0]
        if waste["qty_mt"] > 0 and top["pct"] >= 25:
            out.append({
                "tag": "Wastage",
                "lead": f"{top['name']} drives {top['pct']:.0f}% of scrap this period.",
                "body": f"{top['qty_mt']:.2f} of {waste['qty_mt']:.2f} MT documented wastage.",
            })
    y = ctx["yield"]
    if y["pct"] is not None and y["expected_mt"] is not None and y["expected_mt"] > 0:
        gap = y["actual_mt"] - y["expected_mt"]
        out.append({
            "tag": "Yield",
            "lead": f"Yield {y['pct']:.1f}% vs BOM expected {indian_group(y['expected_mt'], 2)} MT.",
            "body": (
                f"Actual FG {indian_group(y['actual_mt'], 2)} MT "
                f"({'short' if gap < 0 else 'ahead'} {indian_group(abs(gap), 2)} MT)."
            ),
        })
    elif y["pct"] is not None:
        out.append({
            "tag": "Yield",
            "lead": f"Production yield {y['pct']:.1f}% (FG kg ÷ RM consumed kg).",
            "body": f"RM in {indian_group(y['rm_mt'], 2)} MT → FG out {indian_group(y['actual_mt'], 2)} MT.",
        })
    rr = ctx["rm_returns"]
    if rr["rate"] is not None and rr["rate"] >= Decimal("5"):
        names = ", ".join(rr["top"][:3]) or "materials"
        out.append({
            "tag": "Returns",
            "lead": f"RM return rate at {rr['rate']:.1f}% of inward.",
            "body": f"{names} lead debit notes this period.",
        })
    leaks = [v for v in ctx["variance"] if v["bad"]]
    if leaks:
        v = leaks[0]
        out.append({
            "tag": "Leakage",
            "lead": f"{v['material']} shows {v['pct']:+.2f}% variance.",
            "body": f"{v['qty_disp']} / {v['value_disp']} versus formula closing.",
        })
    h = ctx["health"]
    crit, low = h["counts"]["critical"], h["counts"]["low"]
    if crit or low:
        names = ", ".join(r["material"] for r in h["attention"][:2]) or "SKUs"
        out.append({
            "tag": "Stock health",
            "lead": f"{crit} material{'s' if crit != 1 else ''} critical, {low} low.",
            "body": f"{names} need cover — raise POs or hold production.",
        })
    if not out:
        out.append({
            "tag": "Period",
            "lead": "No material exceptions in this window.",
            "body": "Receipts, consumption, yield and closing stock are quiet.",
        })
    return out[:5]


def build(
    date_from: date,
    date_to: date,
    *,
    category_id=None,
    product_id=None,
    include_previous=True,
):
    products = list(
        Product.objects.filter(is_active=True)
        .select_related("unit", "category")
        .prefetch_related("bom_lines__raw_material__unit", "price_history")
        .order_by("name")
    )
    if category_id:
        products = [p for p in products if p.category_id == category_id]
    if product_id:
        products = [p for p in products if p.pk == product_id]
    buckets = classify_products(products)
    by_bucket = defaultdict(list)
    for p in products:
        by_bucket[buckets[p.pk]].append(p)

    opening, period, wastage, closing, truncated = _collect(products, date_from, date_to)
    latest = _latest_rates([p.pk for p in products], date_to)
    rates = {p.pk: _unit_rate(p, date_to, latest, buckets[p.pk]) for p in products}
    period_days = max((date_to - date_from).days + 1, 1)
    threshold = CompanyProfile.get().low_stock_threshold or ZERO

    def field(pid, reason):
        return period[pid].get(reason, ZERO)

    def pack_qty(subset, getter):
        units, kg, val = ZERO, ZERO, ZERO
        per = {}
        for p in subset:
            q = getter(p)
            per[p.pk] = q
            units += q
            kg += qty_to_kg(p, q)
            val += q * (rates.get(p.pk) or ZERO)
        return per, units, kg, _q(val)

    rm_ps = by_bucket["rm"]
    fg_ps = by_bucket["fg"]
    cons_ps = by_bucket["cons"]
    scrap_ps = by_bucket["scrap"]

    rm_recv, _, rm_recv_kg, rm_recv_val_fb = pack_qty(
        rm_ps, lambda p: _pos(field(p.pk, StockLedger.Reason.RAW_PURCHASE)),
    )
    rm_ret, _, rm_ret_kg, rm_ret_val_fb = pack_qty(
        rm_ps, lambda p: _neg_abs(field(p.pk, StockLedger.Reason.PURCHASE_RETURN)),
    )
    rm_cons, _, rm_cons_kg, rm_cons_val = pack_qty(
        rm_ps, lambda p: _neg_abs(field(p.pk, StockLedger.Reason.RAW_CONSUMPTION)),
    )
    rm_open, _, rm_open_kg, _ = pack_qty(rm_ps, lambda p: opening[p.pk])
    rm_waste, _, rm_waste_kg, rm_waste_val = pack_qty(rm_ps, lambda p: wastage[p.pk])
    rm_close, _, rm_close_kg, rm_close_val = pack_qty(rm_ps, lambda p: closing[p.pk])

    fg_prod, _, fg_prod_kg, fg_prod_val = pack_qty(
        fg_ps, lambda p: _pos(field(p.pk, StockLedger.Reason.PRODUCTION)),
    )
    fg_disp, _, fg_disp_kg, fg_disp_val_fb = pack_qty(
        fg_ps, lambda p: _neg_abs(field(p.pk, StockLedger.Reason.DISPATCH)),
    )
    fg_ret, _, fg_ret_kg, fg_ret_val_fb = pack_qty(
        fg_ps, lambda p: _pos(field(p.pk, StockLedger.Reason.SALES_RETURN)),
    )
    fg_open, _, fg_open_kg, _ = pack_qty(fg_ps, lambda p: opening[p.pk])
    fg_waste, _, fg_waste_kg, fg_waste_val = pack_qty(fg_ps, lambda p: wastage[p.pk])
    fg_close, _, fg_close_kg, fg_close_val = pack_qty(fg_ps, lambda p: closing[p.pk])

    rm_ids = [p.pk for p in rm_ps]
    fg_ids = [p.pk for p in fg_ps]
    rm_recv_val = _voucher_purchase_value(
        rm_ids, date_from, date_to, (Purchase.DocType.INVOICE,),
    ) or rm_recv_val_fb
    rm_ret_val = _voucher_purchase_value(
        rm_ids, date_from, date_to, Purchase.DEBIT_TYPES,
    ) or rm_ret_val_fb
    fg_disp_val = _voucher_dispatch_value(fg_ids, date_from, date_to) or fg_disp_val_fb
    fg_ret_val = _voucher_credit_value(fg_ids, date_from, date_to) or fg_ret_val_fb

    cons_close_val = _sum_val(cons_ps, closing, rates)
    scrap_close_val = _sum_val(scrap_ps, closing, rates)
    # Scrap stock + documented wastage value for the donut scrap slice.
    scrap_slice_val = scrap_close_val + rm_waste_val + fg_waste_val

    available_kg = rm_recv_kg - rm_ret_kg
    yield_pct = None
    if rm_cons_kg > 0:
        yield_pct = _q(fg_prod_kg / rm_cons_kg * 100, Q2)

    expected_fg_kg = ZERO
    for p in fg_ps:
        produced_qty = fg_prod.get(p.pk, ZERO)
        if produced_qty <= 0:
            continue
        uw = p.unit_weight_kg
        if uw:
            expected_fg_kg += produced_qty * uw
        else:
            boms = list(p.bom_lines.all())
            if boms:
                raw_kg = ZERO
                for b in boms:
                    raw_kg += qty_to_kg(b.raw_material, b.qty_per_unit * produced_qty)
                expected_fg_kg += raw_kg

    prev = None
    if include_previous:
        pf, pt = previous_window(date_from, date_to)
        prev = build(
            pf, pt,
            category_id=category_id, product_id=product_id,
            include_previous=False,
        )

    def vs(cur, prev_key_kg):
        if not prev:
            return None
        return _delta_pct(cur, prev["raw"][prev_key_kg])

    inward_rate = None
    if rm_recv_kg > 0:
        inward_rate = _q(rm_ret_kg / rm_recv_kg * 100, Q2)
    consume_rate = None
    if available_kg > 0:
        consume_rate = _q(rm_cons_kg / available_kg * 100, Q2)
    dispatch_vs = vs(fg_disp_kg, "fg_disp_kg")
    recv_vs = vs(rm_recv_kg, "rm_recv_kg")

    recon_rm = _recon_card(
        "Raw Material",
        [
            ("Opening Stock", rm_open_kg, ""),
            ("Purchases / Receipts", rm_recv_kg, "+"),
            ("Goods Returns", rm_ret_kg, "−"),
            ("Production Consumption", rm_cons_kg, "−"),
            ("Wastage / Adjustments", rm_waste_kg, "−"),
        ],
        rm_close_kg,
    )
    recon_fg = _recon_card(
        "Finished Goods",
        [
            ("Opening FG Stock", fg_open_kg, ""),
            ("Production", fg_prod_kg, "+"),
            ("Customer Returns", fg_ret_kg, "+"),
            ("Dispatch", fg_disp_kg, "−"),
            ("FG Wastage", fg_waste_kg, "−"),
        ],
        fg_close_kg,
    )

    # Per-SKU tables
    rm_rows = []
    fg_rows = []
    waste_by_cat = defaultdict(lambda: {"qty_kg": ZERO, "value": ZERO})
    variance_rows = []
    health_counts = {"healthy": 0, "low": 0, "critical": 0, "over": 0}
    attention = []
    top_rm_ret = []
    top_fg_ret = []

    for p in products:
        b = buckets[p.pk]
        unit = StockQty.unit_code(p)
        op = opening[p.pk]
        rec = _pos(field(p.pk, StockLedger.Reason.RAW_PURCHASE))
        ret = _neg_abs(field(p.pk, StockLedger.Reason.PURCHASE_RETURN))
        cons = _neg_abs(field(p.pk, StockLedger.Reason.RAW_CONSUMPTION))
        prod = _pos(field(p.pk, StockLedger.Reason.PRODUCTION))
        disp = _neg_abs(field(p.pk, StockLedger.Reason.DISPATCH))
        cret = _pos(field(p.pk, StockLedger.Reason.SALES_RETURN))
        waste = wastage[p.pk]
        close = closing[p.pk]
        rate = rates.get(p.pk) or ZERO
        daily = cons / period_days if cons > 0 else (
            disp / period_days if disp > 0 else ZERO
        )
        days_cover = None
        if daily > 0 and close > 0:
            days_cover = int((close / daily).to_integral_value(rounding=ROUND_HALF_UP))
        elif close <= 0:
            days_cover = 0
        denom = prod + op + cret
        dispatch_pct = _q(disp / denom * 100, Q2) if denom > 0 and b == "fg" else None
        status, status_cls = _health_status(
            close, threshold, days_cover, dispatch_pct, b,
        )
        tracked = op != 0 or rec or ret or cons or prod or disp or cret or waste or close != 0
        if tracked:
            if status_cls == "ok":
                health_counts["healthy"] += 1
            elif status_cls == "low":
                health_counts["low"] += 1
            elif status_cls == "critical":
                health_counts["critical"] += 1
            elif status_cls == "over":
                health_counts["over"] += 1
            if status_cls in {"low", "critical"}:
                attention.append({
                    "material": p.name,
                    "current": fmt_qty(close, unit),
                    "reorder": fmt_qty(threshold, unit) if threshold > 0 else "—",
                    "days": days_cover if days_cover is not None else "—",
                    "action": "Critical" if status_cls == "critical" else "Reorder",
                    "action_cls": status_cls,
                    "sort": days_cover if days_cover is not None else 10**9,
                })
        cat_name = p.category.name if p.category_id else "Other"
        if waste > 0:
            waste_by_cat[cat_name]["qty_kg"] += qty_to_kg(p, waste)
            waste_by_cat[cat_name]["value"] += waste * rate
        # Expected closing from classified formula vs ledger.
        if b == "rm":
            expected = op + rec - ret - cons - waste
        elif b == "fg":
            expected = op + prod + cret - disp - waste
        else:
            expected = close
        var_qty = close - expected
        var_pct = None
        if expected != 0:
            var_pct = _q(var_qty / abs(expected) * 100, Q2)
        elif var_qty != 0:
            var_pct = Decimal("100")
        else:
            var_pct = ZERO
        if op != 0 or rec or ret or cons or prod or disp or cret or waste or close != 0:
            variance_rows.append({
                "material": p.name,
                "expected": expected,
                "system": close,
                "qty": var_qty,
                "value": _q(var_qty * rate),
                "pct": var_pct,
                "unit": unit,
                "flag": "Investigate" if abs(var_pct) > 1 else ("Watch" if var_pct != 0 else "OK"),
                "bad": abs(var_pct) > 1,
                "expected_disp": fmt_qty(expected, unit),
                "system_disp": fmt_qty(close, unit),
                "qty_disp": (
                    f"{'+' if var_qty > 0 else '-'}{indian_group(abs(var_qty), 3, strip=True)} {unit}"
                    if var_qty != 0 else f"0 {unit}"
                ),
                "value_disp": f"₹{indian_group(abs(var_qty * rate), 0)}" if var_qty * rate != 0 else "₹0",
                "pct_disp": f"{var_pct:+.2f}%",
            })
        if b == "rm" and (op or rec or ret or cons or waste or close):
            rm_rows.append({
                "material": p.name,
                "opening": float(op),
                "received": float(rec),
                "returned": float(ret),
                "consumed": float(cons),
                "wastage": float(waste),
                "closing": float(close),
                "avg": float(rate),
                "value": float(_q(close * rate / Decimal("100000"))) if close * rate else 0.0,  # ₹ L
                "value_disp": inr_compact(close * rate),
                "avg_disp": f"₹{indian_group(rate, 2)}/{unit}" if rate else "—",
                "opening_disp": fmt_qty(op, unit),
                "unit": unit,
                "status": status,
                "statusClass": status_cls,
                "bucket": "rm",
            })
            if ret > 0:
                top_rm_ret.append((ret, p.name))
        if b == "fg" and (prod or disp or cret or waste or close):
            val_cr = float(_q(close * rate / Decimal("10000000"))) if close * rate else 0.0
            fg_rows.append({
                "product": p.name,
                "produced": float(prod),
                "dispatched": float(disp),
                "returns": float(cret),
                "wastage": float(waste),
                "closing": float(close),
                "value": val_cr,
                "value_disp": inr_compact(close * rate),
                "dispatchPct": float(dispatch_pct or ZERO),
                "status": status,
                "statusClass": status_cls,
                "unit": unit,
                "bucket": "fg",
            })
            if cret > 0:
                top_fg_ret.append((cret, p.name))

    rm_rows.sort(key=lambda r: r["value"], reverse=True)
    fg_rows.sort(key=lambda r: r["value"], reverse=True)
    attention.sort(key=lambda r: (0 if r["action_cls"] == "critical" else 1, r["sort"]))
    attention = attention[:5]
    top_rm_ret.sort(reverse=True)
    top_fg_ret.sort(reverse=True)

    waste_total_kg = rm_waste_kg + fg_waste_kg
    waste_total_val = rm_waste_val + fg_waste_val
    waste_bars = []
    for name, rec in sorted(waste_by_cat.items(), key=lambda kv: kv[1]["qty_kg"], reverse=True):
        if rec["qty_kg"] <= 0:
            continue
        pct = float(_q(rec["qty_kg"] / waste_total_kg * 100, Q2)) if waste_total_kg else 0
        waste_bars.append({
            "name": name,
            "qty": float(kg_to_mt(rec["qty_kg"])),
            "qty_mt": float(kg_to_mt(rec["qty_kg"])),
            "value": float(_q(rec["value"] / Decimal("100000"))) if rec["value"] else 0,  # L
            "value_disp": inr_compact(rec["value"]),
            "pct": pct,
        })
    waste_pct = None
    if rm_cons_kg > 0:
        waste_pct = _q(waste_total_kg / rm_cons_kg * 100, Q2)
    waste_note = ""
    if waste_bars and waste_total_kg > 0:
        top = waste_bars[0]
        waste_note = (
            f"{top['name']} wastage is {top['pct']:.0f}% of total material wastage "
            f"this period ({top['qty_mt']:.2f} of {kg_to_mt(waste_total_kg):.2f} MT)."
        )

    donut_total = rm_close_val + fg_close_val + cons_close_val + scrap_slice_val
    def slice_pct(v):
        if donut_total <= 0:
            return 0.0
        return float(_q(v / donut_total * 100, Q2))

    series = _monthly_series(products, buckets, date_to)

    raw = {
        "rm_recv_kg": rm_recv_kg, "fg_disp_kg": fg_disp_kg,
        "rm_cons_kg": rm_cons_kg, "fg_prod_kg": fg_prod_kg,
    }

    yield_ctx = {
        "rm_mt": float(kg_to_mt(rm_cons_kg)),
        "actual_mt": float(kg_to_mt(fg_prod_kg)),
        "loss_mt": float(kg_to_mt(waste_total_kg)),
        "expected_mt": float(kg_to_mt(expected_fg_kg)) if expected_fg_kg else None,
        "pct": float(yield_pct) if yield_pct is not None else None,
        "target": float(_q(expected_fg_kg / rm_cons_kg * 100, Q2)) if expected_fg_kg and rm_cons_kg else None,
        "var_pp": None,
    }
    if yield_ctx["pct"] is not None and yield_ctx["target"] is not None:
        yield_ctx["var_pp"] = round(yield_ctx["pct"] - yield_ctx["target"], 1)

    updated = _clock_label()

    kpis = [
        {
            "id": "kpi-rm-in",
            "label": "Raw Material Received",
            "value": inr_compact(rm_recv_val),
            "sub": fmt_mt(rm_recv_kg),
            "meta": "Purchased / received into factory",
            "delta": recv_vs,
            "delta_text": (
                f"{'↑' if recv_vs and recv_vs >= 0 else '↓'} {abs(recv_vs):.1f}% vs previous period"
                if recv_vs is not None else "No prior period"
            ),
            "delta_cls": "up" if recv_vs and recv_vs >= 0 else ("down" if recv_vs is not None else ""),
            "emphasis": False,
            "icon": "in",
        },
        {
            "id": "kpi-rm-return",
            "label": "Raw Material Returned",
            "value": inr_compact(rm_ret_val),
            "sub": fmt_mt(rm_ret_kg),
            "meta": "Goods Return / Debit Notes",
            "delta": inward_rate,
            "delta_text": (
                f"{inward_rate:.1f}% of inward material" if inward_rate is not None else "No inward this period"
            ),
            "delta_cls": "warn" if inward_rate and inward_rate >= 5 else "",
            "emphasis": False,
            "icon": "return",
        },
        {
            "id": "kpi-rm-consumed",
            "label": "Raw Material Consumed",
            "value": inr_compact(rm_cons_val),
            "sub": fmt_mt(rm_cons_kg),
            "meta": "Production consumption",
            "delta": consume_rate,
            "delta_text": (
                f"{consume_rate:.1f}% of available RM" if consume_rate is not None else "No available RM"
            ),
            "delta_cls": "",
            "emphasis": False,
            "icon": "clock",
        },
        {
            "id": "kpi-fg-produced",
            "label": "Finished Goods Produced",
            "value": inr_compact(fg_prod_val),
            "sub": fmt_mt(fg_prod_kg),
            "meta": "Production output",
            "delta": yield_pct,
            "delta_text": (
                f"Production yield {yield_pct:.1f}%" if yield_pct is not None else "No consumption to compare"
            ),
            "delta_cls": "",
            "emphasis": False,
            "icon": "plant",
        },
        {
            "id": "kpi-fg-dispatch",
            "label": "Finished Goods Dispatched",
            "value": inr_compact(fg_disp_val),
            "sub": fmt_mt(fg_disp_kg),
            "meta": "Sales / dispatch",
            "delta": dispatch_vs,
            "delta_text": (
                f"{'↑' if dispatch_vs and dispatch_vs >= 0 else '↓'} {abs(dispatch_vs):.1f}% vs previous period"
                if dispatch_vs is not None else "No prior period"
            ),
            "delta_cls": "up" if dispatch_vs and dispatch_vs >= 0 else ("down" if dispatch_vs is not None else ""),
            "emphasis": False,
            "icon": "truck",
        },
        {
            "id": "kpi-stock-on-hand",
            "label": "Total Stock on Hand",
            "value": inr_compact(rm_close_val + fg_close_val),
            "sub": fmt_mt(rm_close_kg + fg_close_kg),
            "meta": f"RM {inr_compact(rm_close_val)} · FG {inr_compact(fg_close_val)}",
            "delta": None,
            "delta_text": "Current factory position",
            "delta_cls": "up",
            "emphasis": True,
            "icon": "stack",
        },
    ]

    payload = {
        "date_from": date_from,
        "date_to": date_to,
        "updated": updated,
        "truncated": truncated or bool(prev and prev.get("truncated")),
        "kpis": kpis,
        "flow": {
            "inward_mt": fmt_mt(rm_recv_kg),
            "inward_val": inr_compact(rm_recv_val),
            "available_mt": fmt_mt(available_kg),
            "consumed_mt": fmt_mt(rm_cons_kg),
            "consumed_val": inr_compact(rm_cons_val),
            "produced_mt": fmt_mt(fg_prod_kg),
            "produced_val": inr_compact(fg_prod_val),
            "produced_yield": fmt_pct(yield_pct) if yield_pct is not None else "—",
            "dispatched_mt": fmt_mt(fg_disp_kg),
            "dispatched_val": inr_compact(fg_disp_val),
            "fg_stock_mt": fmt_mt(fg_close_kg),
            "fg_stock_val": inr_compact(fg_close_val),
            "rm_return_mt": fmt_mt(rm_ret_kg),
            "rm_return_val": inr_compact(rm_ret_val),
            "rm_close_mt": fmt_mt(rm_close_kg),
            "rm_close_val": inr_compact(rm_close_val),
            "fg_return_mt": fmt_mt(fg_ret_kg),
            "fg_return_val": inr_compact(fg_ret_val),
            "fg_waste_mt": fmt_mt(fg_waste_kg),
        },
        "recon_rm": recon_rm,
        "recon_fg": recon_fg,
        "recon_ok": recon_rm["ok"] and recon_fg["ok"],
        "rm_rows": rm_rows[:40],
        "fg_rows": fg_rows[:40],
        "wastage": {
            "value": inr_compact(waste_total_val),
            "qty_mt": float(kg_to_mt(waste_total_kg)),
            "qty_disp": fmt_mt(waste_total_kg),
            "pct": float(waste_pct) if waste_pct is not None else None,
            "pct_disp": fmt_pct(waste_pct) if waste_pct is not None else "—",
            "bars": waste_bars,
            "note": waste_note,
        },
        "rm_returns": {
            "qty_disp": fmt_mt(rm_ret_kg),
            "value": inr_compact(rm_ret_val),
            "rate": inward_rate,
            "rate_disp": fmt_pct(inward_rate) if inward_rate is not None else "—",
            "top": [n for _, n in top_rm_ret[:4]],
        },
        "fg_returns": {
            "qty_disp": fmt_mt(fg_ret_kg),
            "value": inr_compact(fg_ret_val),
            "rate": _q(fg_ret_kg / fg_disp_kg * 100, Q2) if fg_disp_kg else None,
            "top": [n for _, n in top_fg_ret[:4]],
        },
        "stock_value": {
            "total": inr_compact(donut_total),
            "rm": inr_compact(rm_close_val),
            "fg": inr_compact(fg_close_val),
            "cons": inr_compact(cons_close_val),
            "scrap": inr_compact(scrap_slice_val),
            "pct": {
                "rm": slice_pct(rm_close_val),
                "fg": slice_pct(fg_close_val),
                "cons": slice_pct(cons_close_val),
                "scrap": slice_pct(scrap_slice_val),
            },
        },
        "health": {
            "counts": health_counts,
            "attention": attention,
        },
        "variance": sorted(variance_rows, key=lambda r: abs(r["pct"]), reverse=True)[:40],
        "yield": yield_ctx,
        "series": series,
        "raw": raw,
        "prev_raw": prev["raw"] if prev else None,
    }
    payload["fg_returns"]["rate_disp"] = (
        fmt_pct(payload["fg_returns"]["rate"]) if payload["fg_returns"]["rate"] is not None else "—"
    )
    payload["insights"] = _insights(payload)
    return payload
