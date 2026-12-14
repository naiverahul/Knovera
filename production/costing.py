"""Cost sheets on top of ``core.costing`` (do not duplicate its BOM roll-up).

* Material = ``core.costing.unit_cost`` (purchase averages rolled up through the
  multi-stage BOM: chemicals -> compound -> bare wire -> wire).
* Conversion = per-kg rate of each stage we run (``CostSetting``), added at every
  in-house stage in the chain, so a wire's cost carries the compounding, drawing
  and extrusion conversion of what went into it.
* Actual (a month with runs): cost of the inputs really consumed + conversion on
  everything the machines processed (good + scrap) / good output.
* Standard (no runs): BOM roll-up + conversion per unit.
"""

from decimal import ROUND_HALF_UP, Decimal

from core import costing as core_costing

from .models import PLAN_STAGE_FOR_PRODUCT, CostSetting, ProductionRun

TWO = Decimal("0.01")
FOUR = Decimal("0.0001")
ZERO = Decimal("0")
MAX_DEPTH = core_costing.MAX_BOM_DEPTH


def rates() -> dict:
    return dict(CostSetting.objects.values_list("stage", "conversion_per_kg"))


def standard_conversion(product, rate_map=None, as_of=None, depth=0, seen=frozenset()) -> Decimal:
    """Conversion per unit of ``product`` through every in-house stage of its BOM."""
    rate_map = rates() if rate_map is None else rate_map
    stage = PLAN_STAGE_FOR_PRODUCT.get(product.stage)
    total = Decimal(rate_map.get(stage, ZERO) or ZERO)
    if depth >= MAX_DEPTH:
        return total
    seen = seen | {product.pk}
    for line in product.bom_lines.select_related("raw_material"):
        comp = line.raw_material
        if comp.pk in seen or core_costing.average_raw_cost(comp, as_of):
            continue  # bought at a price: no conversion of ours inside it
        if comp.bom_lines.exists():
            total += line.qty_per_unit * standard_conversion(comp, rate_map, as_of, depth + 1, seen)
    return total


def full_unit_cost(product, rate_map=None, as_of=None) -> Decimal:
    """Cost of one unit as an input: material roll-up plus conversion of its in-house stages."""
    material = core_costing.unit_cost(product, as_of)
    if product.bom_lines.exists():
        return material + standard_conversion(product, rate_map, as_of)
    return material


def standard_sheet(product, rate_map=None) -> dict:
    rate_map = rates() if rate_map is None else rate_map
    material = core_costing.bom_unit_cost(product) or core_costing.average_raw_cost(product)
    conv = standard_conversion(product, rate_map) if product.bom_lines.exists() else ZERO
    rows = []
    for line in product.bom_lines.select_related("raw_material", "raw_material__unit"):
        comp = line.raw_material
        rate = full_unit_cost(comp, rate_map)
        rows.append({
            "item": comp.name, "qty": str(line.qty_per_unit), "rate": str(rate.quantize(TWO)),
            "amount": str((line.qty_per_unit * rate).quantize(TWO, ROUND_HALF_UP)),
        })
    total = material + conv
    return {
        "qty_made": ZERO, "material": material.quantize(TWO), "conversion": conv.quantize(TWO),
        "total": total.quantize(TWO), "unit_cost": total.quantize(FOUR),
        "standard_unit_cost": total.quantize(FOUR), "source": "standard", "detail": rows,
    }


def month_range(month: str):
    from datetime import date

    y, m = (int(x) for x in month.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return start, end


def sheet(product, month: str, rate_map=None) -> dict:
    """Cost sheet for ``product`` in ``month`` (YYYY-MM). Actual if it had runs, else standard."""
    rate_map = rates() if rate_map is None else rate_map
    std = standard_sheet(product, rate_map)
    start, end = month_range(month)
    runs = list(
        ProductionRun.objects.filter(product=product, work_date__gte=start, work_date__lt=end)
        .prefetch_related("inputs__product")
    )
    if not runs:
        return std
    qty = sum((r.qty_out for r in runs), ZERO)
    material = ZERO
    conv = ZERO
    by_item = {}
    for r in runs:
        conv += (r.qty_out + r.scrap_qty) * Decimal(rate_map.get(r.stage, ZERO) or ZERO)
        for i in r.inputs.all():
            rate = full_unit_cost(i.product, rate_map, r.work_date)
            amt = i.qty * rate
            material += amt
            row = by_item.setdefault(i.product_id, {"item": i.product.name, "qty": ZERO, "amount": ZERO})
            row["qty"] += i.qty
            row["amount"] += amt
    total = material + conv
    detail = [
        {"item": v["item"], "qty": str(v["qty"]),
         "rate": str((v["amount"] / v["qty"]).quantize(TWO)) if v["qty"] else "0.00",
         "amount": str(v["amount"].quantize(TWO))}
        for v in by_item.values()
    ]
    return {
        "qty_made": qty, "material": material.quantize(TWO), "conversion": conv.quantize(TWO),
        "total": total.quantize(TWO),
        "unit_cost": (total / qty).quantize(FOUR) if qty else ZERO,
        "standard_unit_cost": std["standard_unit_cost"], "source": "actual", "detail": detail,
    }
