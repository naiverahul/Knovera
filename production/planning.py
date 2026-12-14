"""Plan suggestions: what is short, and which machine should make it."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from core import booking_position
from core.models import Product, StockLedger
from core.stock import StockQty

from .models import PLAN_STAGE_FOR_PRODUCT, Downtime, Machine, PlanLine

ZERO = Decimal("0")
USE_REASONS = (StockLedger.Reason.DISPATCH, StockLedger.Reason.RAW_CONSUMPTION)


def monthly_use(product_ids, days=90) -> dict:
    """{product_id: average qty used per 30 days} from dispatches and consumption."""
    ids = list(product_ids)
    if not ids:
        return {}
    since = timezone.now() - timedelta(days=days)
    rows = (
        StockLedger.objects.filter(product_id__in=ids, reason__in=USE_REASONS, created_at__gte=since)
        .values("product_id").annotate(q=Sum(StockQty.row_qty_expr()))
    )
    return {r["product_id"]: -(r["q"] or ZERO) * 30 / days for r in rows if (r["q"] or ZERO) < 0}


def shortages(day=None):
    """[(product, qty_needed, reason)] for items we make.

    Need = open booking demand (committed sale lines; for compound / bare, the
    manufacturing demand of the bookings) + minimum-stock target - stock on hand.
    """
    prods = list(
        Product.objects.for_picker(stage="finished,bare,compound").filter(is_active=True).select_related("unit")
    )
    ids = [p.pk for p in prods]
    booked = defaultdict(lambda: ZERO)
    for pid, qty in booking_position.committed_map(ids).items():
        booked[pid] += qty
    for pid, qty in booking_position.manufacturing_demand().items():
        if pid in ids:
            booked[pid] += qty
    use = monthly_use(ids)
    out = []
    for p in prods:
        want = booked.get(p.pk, ZERO)
        target = Decimal(use.get(p.pk, ZERO)) * (p.min_cover_months or ZERO)
        have = p.cached_stock if p.cached_stock is not None else ZERO
        short = want + target - have
        if short <= 0:
            continue
        why = []
        if want:
            why.append(f"bookings {want:g}")
        if target:
            why.append(f"minimum stock {target:.0f}")
        out.append((p, short.quantize(Decimal("1")), f"{', '.join(why)}; in stock {have:g}"))
    out.sort(key=lambda r: -r[1])
    return out


def first_free_machine(stage, taken=()):
    """First active machine of the stage that is running (no open downtime) and not in ``taken``.

    When all are busy, falls back to the first machine that is not stopped, then the first one.
    """
    machines = list(Machine.objects.filter(stage=stage, is_active=True).order_by("code"))
    stopped = set(Downtime.objects.filter(ended_at__isnull=True, machine__stage=stage).values_list("machine_id", flat=True))
    for m in machines:
        if m.pk not in taken and m.pk not in stopped:
            return m
    for m in machines:
        if m.pk not in stopped:
            return m
    return machines[0] if machines else None


def suggest(plan) -> int:
    """Fill the plan from shortages: each product goes to the first free machine of its stage.

    finished -> extrusion, bare -> drawing, compound -> compound. Lines already on
    the plan keep their machines busy; when every machine is taken the first is reused.
    """
    taken = {s: set(plan.lines.filter(machine__stage=s).values_list("machine_id", flat=True)) for s in set(PLAN_STAGE_FOR_PRODUCT.values())}
    n = 0
    for product, qty, reason in shortages(plan.day):
        stage = PLAN_STAGE_FOR_PRODUCT.get(product.stage)
        machine = first_free_machine(stage, taken.get(stage, ())) if stage else None
        if machine is None:
            continue
        taken.setdefault(stage, set()).add(machine.pk)
        PlanLine.objects.create(plan=plan, machine=machine, product=product, qty=qty, reason=reason[:120])
        n += 1
    return n
