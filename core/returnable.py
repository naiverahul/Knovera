"""Returnable packing material — optional stock, separate from copper kg.

Empty store starts at 0 and may go negative. Production consumes empties.
Dispatch posts packing to the customer account only (finished kg is StockLedger).
Empty return restores empties at plant and clears the customer account.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Sum

from .models import Bill, BillLine, BillPackingLine, PackagingType, ReturnableLedger, local_noon

ZERO = Decimal("0")

SHORT_LABEL = {
    PackagingType.CODE_WHITE: "W",
    PackagingType.CODE_BLACK: "B",
    PackagingType.CODE_CHARAK: "Charak",
}

FULL_NAME = {
    PackagingType.CODE_WHITE: "White Reel",
    PackagingType.CODE_BLACK: "Black Reel",
}


def _qty(value) -> Decimal:
    if value in (None, "", False):
        return ZERO
    try:
        q = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ZERO
    return q if q > 0 else ZERO


def normalize_packing_qty(raw) -> dict[str, str]:
    """Keep only positive counts, stringify for JSON stability."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for code, value in raw.items():
        key = str(code or "").strip().lower()
        qty = _qty(value)
        if key and qty > 0:
            out[key] = format(qty.normalize(), "f")
    return out


def packing_full_name(ptype) -> str:
    """Master full name. Default White/Black print as White Reel / Black Reel."""
    if ptype is None:
        return ""
    alias = FULL_NAME.get(getattr(ptype, "code", ""))
    name = (getattr(ptype, "name", None) or "").strip()
    if alias and name in {"", alias.replace(" Reel", ""), alias}:
        return alias
    return name or alias or str(getattr(ptype, "code", "") or "")


def format_qty(value) -> str:
    if value in (None, ""):
        return ""
    try:
        q = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ""
    if q == q.to_integral_value():
        return str(int(q))
    return format(q.normalize(), "f")


def packing_tare_kg(qty_map) -> Decimal:
    types = {t.code: t for t in PackagingType.objects.all()}
    total = ZERO
    for code, raw in normalize_packing_qty(qty_map).items():
        ptype = types.get(code)
        if ptype is None:
            continue
        total += _qty(raw) * (ptype.tare_kg or ZERO)
    return total


def packing_entries(qty_map) -> list[tuple]:
    types = {t.code: t for t in PackagingType.objects.all()}
    out = []
    for code, raw in normalize_packing_qty(qty_map).items():
        ptype = types.get(str(code).lower())
        qty = _qty(raw)
        if ptype is None or qty <= 0:
            continue
        out.append((ptype, qty))
    return out


def dispatch_line_print_rows(line) -> list[dict]:
    """Print cells: Item Name | UNIT | Gross WT | Nos | Wt of Pkg | Pkg | Net WT."""
    from .stock import StockQty

    product = getattr(line, "product", None)
    unit = StockQty.print_unit(product)
    name = getattr(product, "name", "") or ""
    is_kg = StockQty.is_kg(product)
    entries = packing_entries(getattr(line, "packing_qty", None) or {})
    if is_kg:
        gross = line.weight_kg if line.weight_kg is not None else line.units
        net = line.units
        if not entries:
            return [{
                "name": name, "unit": unit, "gross": format_qty(gross),
                "nos": "", "pkg_wt": "", "pkg": "", "pkg_total": "",
                "net": format_qty(net),
            }]
        rows = []
        for i, (ptype, qty) in enumerate(entries):
            rows.append({
                "name": name if i == 0 else "",
                "unit": unit if i == 0 else "",
                "gross": format_qty(gross) if i == 0 else "",
                "nos": format_qty(qty),
                "pkg_wt": format_qty(ptype.tare_kg),
                "pkg": packing_full_name(ptype),
                "pkg_total": format_qty(qty * (ptype.tare_kg or ZERO)),
                "net": format_qty(net) if i == 0 else "",
            })
        return rows
    return [{
        "name": name, "unit": unit, "gross": "",
        "nos": "", "pkg_wt": "", "pkg": "", "pkg_total": "",
        "net": format_qty(line.weight_kg) if line.weight_kg is not None else "",
    }]


def format_packing(raw) -> str:
    """Paper-style '38(W) 12(B)'."""
    parts = []
    types = {t.code: t for t in PackagingType.objects.all()} if raw else {}
    for code, value in (raw or {}).items():
        qty = _qty(value)
        if qty <= 0:
            continue
        t = types.get(str(code).lower())
        label = (t.short_label if t else "") or SHORT_LABEL.get(str(code).lower(), str(code))
        shown = str(int(qty)) if qty == qty.to_integral_value() else format(qty, "f")
        parts.append(f"{shown}({label})")
    return " ".join(parts)


def allowed_type_codes(category) -> set[str]:
    if not category:
        return set()
    codes = set()
    if category.tracks_returnable_packaging:
        codes.update(category.packaging_types.values_list("code", flat=True))
    codes.update(
        category.variables.exclude(packaging_type=None)
        .values_list("packaging_type__code", flat=True)
    )
    return {c for c in codes if c}


def allowed_packing_types(category):
    codes = allowed_type_codes(category)
    if not codes:
        return []
    return list(PackagingType.objects.filter(code__in=codes, is_active=True).order_by("sort_order", "name"))


def variable_code_to_type(category) -> dict:
    """Rate-sheet input code → PackagingType. Flagged variables win over rate_qty_code."""
    if not category:
        return {}
    mapped = {}
    for var in category.variables.exclude(packaging_type=None).select_related("packaging_type"):
        ptype = var.packaging_type
        if ptype and ptype.is_active:
            mapped[var.code] = ptype
    if mapped:
        return mapped
    allowed = allowed_type_codes(category)
    if not allowed:
        return {}
    for t in PackagingType.objects.filter(is_active=True, code__in=allowed):
        if t.rate_qty_code:
            mapped[t.rate_qty_code] = t
    return mapped


def type_code_to_variable_code(category) -> dict[str, str]:
    """Packing type code → rate-sheet input code."""
    return {t.code: code for code, t in variable_code_to_type(category).items()}


def packing_qty_from_rate_calc(product, rate_calc) -> dict[str, str]:
    """Map flagged rate-sheet inputs (no of reels) to packing codes."""
    cat = getattr(product, "category", None) if product else None
    return packing_qty_from_inputs(cat, rate_calc_input_values(rate_calc))


def rate_calc_input_values(rate_calc) -> dict:
    """Inputs plus snapshot rows, so old bills without a clean inputs dict still map."""
    calc = rate_calc or {}
    values = dict(calc.get("inputs") or {})
    for row in calc.get("results") or []:
        code = row.get("code")
        if not code or row.get("value") is None:
            continue
        values.setdefault(code, row["value"])
    return values


def packing_qty_from_bill_line(line) -> dict[str, str]:
    """Packing rows stored on the bill line."""
    if line is None or not getattr(line, "pk", None):
        return {}
    rows = getattr(line, "_prefetched_objects_cache", {}).get("packing_items")
    if rows is None:
        rows = line.packing_items.select_related("packaging_type").all()
    out = {}
    for row in rows:
        qty = _qty(row.qty)
        if qty <= 0:
            continue
        code = getattr(row.packaging_type, "code", None) or ""
        if code:
            out[code] = format(qty.normalize(), "f")
    return out


def set_line_packing_from_qty(line, packing_qty) -> None:
    """Replace a bill line's packing rows from a code→qty map (dispatch → bill)."""
    if line is None or not getattr(line, "pk", None):
        return
    types = {t.code: t for t in PackagingType.objects.filter(is_active=True)}
    BillPackingLine.objects.filter(bill_line=line).delete()
    to_create = []
    for code, raw in normalize_packing_qty(packing_qty).items():
        ptype = types.get(code)
        qty = _qty(raw)
        if ptype is None or qty <= 0:
            continue
        to_create.append(BillPackingLine(
            bill_id=line.bill_id, bill_line=line, packaging_type=ptype, qty=qty,
        ))
    if to_create:
        BillPackingLine.objects.bulk_create(to_create)


def save_bill_packing_from_payload(bill, formset, raw) -> None:
    """Persist packing_json posted with the sales voucher (index-aligned to formset)."""
    try:
        payload = json.loads(raw or "[]")
    except (TypeError, ValueError):
        payload = []
    if not isinstance(payload, list):
        payload = []
    valid = set(PackagingType.objects.filter(is_active=True).values_list("pk", flat=True))
    BillPackingLine.objects.filter(bill=bill).delete()
    to_create = []
    for i, form in enumerate(formset.forms):
        cd = getattr(form, "cleaned_data", None) or {}
        if not cd or cd.get("DELETE"):
            continue
        line = form.instance
        if not line.pk or not line.product_id:
            continue
        rows = payload[i] if i < len(payload) else []
        if not isinstance(rows, list):
            continue
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                tid = int(row.get("type_id"))
            except (TypeError, ValueError):
                continue
            if tid not in valid or tid in seen:
                continue
            qty = _qty(row.get("qty"))
            if qty <= 0:
                continue
            seen.add(tid)
            to_create.append(BillPackingLine(
                bill=bill, bill_line=line, packaging_type_id=tid, qty=qty,
            ))
    if to_create:
        BillPackingLine.objects.bulk_create(to_create)
    _sync_saved_lines_with_rate_calc(bill)


def effective_packing_qty(line) -> dict[str, str]:
    """Packing qty is the category rate-sheet reel count. No separate bill packing box."""
    leftover = packing_qty_from_bill_line(line)
    product = getattr(line, "product", None)
    cat = getattr(product, "category", None) if product else None
    mapped = variable_code_to_type(cat) if cat else {}
    if not mapped:
        return leftover
    values = rate_calc_input_values(getattr(line, "rate_calc", None))
    if not any(code in values for code in mapped):
        return leftover
    return packing_qty_from_inputs(cat, values)


def sync_line_packing_with_rate_calc(line) -> dict[str, str]:
    """Persist packing rows so reel counts on the rate sheet post to the packing account."""
    qty = effective_packing_qty(line)
    set_line_packing_from_qty(line, qty)
    return qty


def _sync_saved_lines_with_rate_calc(bill) -> None:
    lines = (
        bill.lines.filter(product__isnull=False)
        .select_related("product__category")
        .prefetch_related(
            "product__category__variables__packaging_type",
            "packing_items__packaging_type",
        )
    )
    for line in lines:
        sync_line_packing_with_rate_calc(line)


def backfill_bill_packing_from_rate(*, sync_ledger=True) -> tuple[int, int]:
    """Copy category reel counts from saved bills onto packing rows and the packing account."""
    n_lines = 0
    touched = set()
    qs = (
        BillLine.objects.filter(product__isnull=False)
        .select_related("product__category")
        .prefetch_related(
            "product__category__variables__packaging_type",
            "packing_items__packaging_type",
        )
    )
    for line in qs:
        before = packing_qty_from_bill_line(line)
        after = effective_packing_qty(line)
        if before == after:
            continue
        set_line_packing_from_qty(line, after)
        n_lines += 1
        touched.add(line.bill_id)
    n_slips = 0
    if sync_ledger and touched:
        for bill in Bill.objects.filter(pk__in=touched, dispatch_id__isnull=False):
            bill.sync_returnable_packing()
            n_slips += 1
    return n_lines, n_slips


def packing_qty_from_inputs(category, inputs: dict) -> dict[str, str]:
    out = {}
    for code, ptype in variable_code_to_type(category).items():
        qty = _qty((inputs or {}).get(code))
        if qty > 0:
            out[ptype.code] = format(qty.normalize(), "f")
    return out


def merge_packing_into_inputs(category, inputs: dict, packing_qty) -> dict:
    """Dispatch packing counts win over last-billed defaults for mapped rate codes."""
    merged = dict(inputs or {})
    type_to_var = type_code_to_variable_code(category)
    for code, qty in normalize_packing_qty(packing_qty).items():
        var_code = type_to_var.get(code)
        if var_code:
            merged[var_code] = float(_qty(qty))
    return merged


def sync_category_packing_from_variables(category) -> None:
    """Turn on packing tracking for types flagged on rate-sheet inputs."""
    if not category:
        return
    type_ids = list(
        category.variables.exclude(packaging_type=None)
        .values_list("packaging_type_id", flat=True)
        .distinct()
    )
    if not type_ids:
        return
    if not category.tracks_returnable_packaging:
        category.tracks_returnable_packaging = True
        category.save(update_fields=["tracks_returnable_packaging"])
    category.packaging_types.add(*type_ids)


def plant_qty(packaging_type, location=None) -> Decimal:
    qs = ReturnableLedger.objects.filter(
        packaging_type=packaging_type, party__isnull=True,
    )
    if location:
        qs = qs.filter(location=location)
    agg = qs.aggregate(s=Sum("delta_qty"))
    return agg["s"] or ZERO


def customer_qty(party, packaging_type) -> Decimal:
    if party is None:
        return ZERO
    agg = ReturnableLedger.objects.filter(
        packaging_type=packaging_type, party=party,
    ).aggregate(s=Sum("delta_qty"))
    return agg["s"] or ZERO


def plant_balances() -> list[dict]:
    """Per type: total at plant plus the empty / loaded-on-stock split."""
    Loc = ReturnableLedger.Location
    grouped = {
        (row["packaging_type_id"], row["location"]): row["s"] or ZERO
        for row in ReturnableLedger.objects.filter(party__isnull=True)
        .values("packaging_type_id", "location")
        .annotate(s=Sum("delta_qty"))
    }
    rows = []
    for t in PackagingType.objects.filter(is_active=True):
        empty = grouped.get((t.pk, Loc.EMPTY), ZERO)
        loaded = grouped.get((t.pk, Loc.LOADED), ZERO)
        rows.append({"type": t, "qty": empty + loaded, "empty": empty, "loaded": loaded})
    return rows


def customer_balances(party=None) -> list[dict]:
    """Outstanding empties by customer × type (qty != 0)."""
    qs = ReturnableLedger.objects.filter(party__isnull=False)
    if party is not None:
        qs = qs.filter(party=party)
    grouped = (
        qs.values("party_id", "party__name", "party__code", "packaging_type_id")
        .annotate(qty=Sum("delta_qty"))
        .order_by("party__name", "packaging_type_id")
    )
    types = {t.pk: t for t in PackagingType.objects.all()}
    out = []
    for row in grouped:
        qty = row["qty"] or ZERO
        if qty == 0:
            continue
        t = types.get(row["packaging_type_id"])
        if t is None:
            continue
        out.append({
            "party_id": row["party_id"],
            "party_name": row["party__name"],
            "party_code": row["party__code"],
            "type": t,
            "qty": qty,
        })
    return out


def _dispatch_is_billed(dispatch) -> bool:
    return Bill.objects.filter(dispatch_id=dispatch.pk).exists()


def _totals_from_dispatch(dispatch) -> dict:
    """packaging_type → qty issued on this slip."""
    types = {t.code: t for t in PackagingType.objects.filter(is_active=True)}
    totals = defaultdict(lambda: ZERO)
    billed = _dispatch_is_billed(dispatch)
    lines = dispatch.lines.select_related("product__category").prefetch_related(
        "product__category__packaging_types",
        "product__category__variables__packaging_type",
    )
    for line in lines:
        cat = line.product.category if line.product_id else None
        allowed = allowed_type_codes(cat)
        qty_map = normalize_packing_qty(line.packing_qty)
        if not billed and not allowed:
            continue
        for code, raw in qty_map.items():
            if not billed and code not in allowed:
                continue
            ptype = types.get(code)
            if ptype is None:
                continue
            totals[ptype] += _qty(raw)
    return {t: q for t, q in totals.items() if q > 0}


def dispatch_ledger_when(dispatch):
    """Slip date, not the later packing-adjust / gate clock."""
    return getattr(dispatch, "created_at", None)


def production_ledger_when(entry):
    return local_noon(getattr(entry, "entry_date", None))


def empty_return_ledger_when(empty_return):
    return local_noon(getattr(empty_return, "return_date", None))


def ledger_when(row):
    """Date shown on packing ledger: related document date, else row stamp."""
    if row.dispatch_id and getattr(row, "dispatch", None):
        when = dispatch_ledger_when(row.dispatch)
        if when is not None:
            return when
    if row.production_id and getattr(row, "production", None):
        when = production_ledger_when(row.production)
        if when is not None:
            return when
    if row.empty_return_id and getattr(row, "empty_return", None):
        when = empty_return_ledger_when(row.empty_return)
        if when is not None:
            return when
    return row.created_at


def _stamp_created(pks, when):
    if when is None or not pks:
        return
    ReturnableLedger.objects.filter(pk__in=list(pks)).update(created_at=when)


@transaction.atomic
def post_dispatch_issue(dispatch, user=None) -> bool:
    if ReturnableLedger.objects.filter(
        dispatch=dispatch, reason=ReturnableLedger.Reason.ISSUE,
    ).exists():
        return False
    totals = _totals_from_dispatch(dispatch)
    created = []
    for ptype, qty in totals.items():
        row = ReturnableLedger.objects.create(
            packaging_type=ptype, party=dispatch.party, delta_qty=qty,
            reason=ReturnableLedger.Reason.ISSUE, dispatch=dispatch,
            created_by=user, note=f"Issue {dispatch.slip_no}",
        )
        created.append(row.pk)
    _stamp_created(created, dispatch_ledger_when(dispatch))
    return bool(totals)


@transaction.atomic
def reverse_dispatch_issue(dispatch, user=None) -> bool:
    note = f"Cancel slip {dispatch.slip_no} packing"
    if ReturnableLedger.objects.filter(
        dispatch=dispatch, reason=ReturnableLedger.Reason.ADJUSTMENT, note=note,
    ).exists():
        return False
    rows = list(ReturnableLedger.objects.filter(
        dispatch=dispatch, reason=ReturnableLedger.Reason.ISSUE,
    ))
    if not rows:
        return False
    created = []
    for row in rows:
        adj = ReturnableLedger.objects.create(
            packaging_type=row.packaging_type, party=row.party,
            delta_qty=-row.delta_qty, location=row.location,
            reason=ReturnableLedger.Reason.ADJUSTMENT,
            dispatch=dispatch, created_by=user, note=note,
        )
        created.append(adj.pk)
    _stamp_created(created, dispatch_ledger_when(dispatch))
    return True


def align_dispatch_ledger(dispatch, when):
    ReturnableLedger.objects.filter(dispatch=dispatch).update(created_at=when)


@transaction.atomic
def sync_dispatch_issue(dispatch, user=None) -> bool:
    """Bring this slip's packing ledger in line with current line counts."""
    desired = _totals_from_dispatch(dispatch)
    posted = defaultdict(lambda: ZERO)
    for row in ReturnableLedger.objects.filter(
        dispatch=dispatch, party_id=dispatch.party_id,
    ):
        posted[row.packaging_type_id] += row.delta_qty
    types = {t.pk: t for t in PackagingType.objects.all()}
    desired_by_id = {t.pk: q for t, q in desired.items()}
    changed = False
    for pid in set(desired_by_id) | set(posted):
        ptype = types.get(pid)
        if ptype is None:
            continue
        want = desired_by_id.get(pid, ZERO)
        have = posted.get(pid, ZERO)
        delta = want - have
        if delta == 0:
            continue
        reason = (
            ReturnableLedger.Reason.ISSUE
            if have == ZERO and want > 0
            else ReturnableLedger.Reason.ADJUSTMENT
        )
        note = (
            f"Issue {dispatch.slip_no}"
            if reason == ReturnableLedger.Reason.ISSUE
            else f"Adjust {dispatch.slip_no} packing"
        )
        ReturnableLedger.objects.create(
            packaging_type=ptype, party=dispatch.party, delta_qty=delta,
            reason=reason, dispatch=dispatch, created_by=user, note=note,
        )
        changed = True
    if changed:
        align_dispatch_ledger(dispatch, dispatch_ledger_when(dispatch))
    return changed


@transaction.atomic
def sync_production_packing(entry, user=None, desired_override=None) -> bool:
    """Match empty-store consumption to this voucher's packing counts.

    Pass desired_override={} to reverse everything (delete path).
    Empty store may go negative. Finished qty lives on StockLedger, not here.
    """
    Loc = ReturnableLedger.Location
    types_by_code = {t.code: t for t in PackagingType.objects.filter(is_active=True)}
    if desired_override is None:
        desired = defaultdict(lambda: ZERO)
        for line in entry.lines.all():
            for code, raw in normalize_packing_qty(line.packing_qty).items():
                ptype = types_by_code.get(code)
                if ptype is not None:
                    desired[ptype.pk] += _qty(raw)
    else:
        desired = dict(desired_override)
    posted = defaultdict(lambda: ZERO)
    for row in ReturnableLedger.objects.filter(
        production=entry, party__isnull=True, location=Loc.EMPTY,
    ):
        posted[row.packaging_type_id] += row.delta_qty
    types = {t.pk: t for t in PackagingType.objects.all()}
    changed = False
    for pid in set(desired) | set(posted):
        ptype = types.get(pid)
        if ptype is None:
            continue
        want = -desired.get(pid, ZERO)
        have = posted.get(pid, ZERO)
        delta = want - have
        if delta == 0:
            continue
        note = f"Production #{entry.doc_no}"
        row = ReturnableLedger.objects.create(
            packaging_type=ptype, party=None, delta_qty=delta, location=Loc.EMPTY,
            reason=ReturnableLedger.Reason.PRODUCTION, production=entry,
            created_by=user, note=note,
        )
        _stamp_created([row.pk], production_ledger_when(entry))
        changed = True
    return changed


@transaction.atomic
def post_empty_return(empty_return, user=None) -> bool:
    if ReturnableLedger.objects.filter(empty_return=empty_return).exists():
        return False
    posted = False
    created = []
    for line in empty_return.lines.select_related("packaging_type"):
        qty = _qty(line.qty)
        if qty <= 0:
            continue
        created.append(ReturnableLedger.objects.create(
            packaging_type=line.packaging_type, party=empty_return.party,
            delta_qty=-qty, reason=ReturnableLedger.Reason.EMPTY_RETURN,
            empty_return=empty_return, created_by=user,
            note=f"Return {empty_return.slip_no}",
        ).pk)
        created.append(ReturnableLedger.objects.create(
            packaging_type=line.packaging_type, party=None,
            delta_qty=qty, location=ReturnableLedger.Location.EMPTY,
            reason=ReturnableLedger.Reason.EMPTY_RETURN,
            empty_return=empty_return, created_by=user,
            note=f"Return {empty_return.slip_no}",
        ).pk)
        posted = True
    _stamp_created(created, empty_return_ledger_when(empty_return))
    return posted
