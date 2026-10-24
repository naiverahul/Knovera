"""Returnable packing material — optional stock, separate from copper kg.

Factory stock starts at 0 and may go negative.
Dispatch is the sole plant-debiting event.
Empty return restores plant and clears the customer account.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum

from .models import (
    Bill, BillPackingLine, Dispatch, DispatchPackingLine, PackingMaterial,
    PackingTransaction, Product, ProductionEntryLine, local_noon,
)

ZERO = Decimal("0")

SHORT_LABEL = {
    PackingMaterial.CODE_WHITE: "W",
    PackingMaterial.CODE_BLACK: "B",
    PackingMaterial.CODE_CHARAK: "Charak",
}

FULL_NAME = {
    PackingMaterial.CODE_WHITE: "White Reel",
    PackingMaterial.CODE_BLACK: "Black Reel",
}

# Physical reels at the factory. Size + W/B. Not a product stock row.
FACTORY_REEL_STOCK = (
    {"size": 165, "type": "W", "qty": Decimal("49"), "weight": Decimal("177.030")},
    {"size": 190, "type": "W", "qty": Decimal("74"), "weight": Decimal("305.680")},
    {"size": 195, "type": "B", "qty": Decimal("40"), "weight": Decimal("189.000")},
    {"size": 195, "type": "W", "qty": Decimal("65"), "weight": Decimal("220.750")},
    {"size": 203, "type": "W", "qty": Decimal("9"), "weight": Decimal("38.830")},
    {"size": 208, "type": "W", "qty": Decimal("5"), "weight": Decimal("15.550")},
    {"size": 215, "type": "W", "qty": Decimal("52"), "weight": Decimal("243.230")},
    {"size": 223, "type": "W", "qty": Decimal("72"), "weight": Decimal("321.330")},
    {"size": 232, "type": "W", "qty": Decimal("68"), "weight": Decimal("223.710")},
    {"size": 240, "type": "W", "qty": Decimal("70"), "weight": Decimal("318.510")},
    {"size": 248, "type": "W", "qty": Decimal("58"), "weight": Decimal("279.960")},
    {"size": 260, "type": "W", "qty": Decimal("1"), "weight": Decimal("9.870")},
    {"size": 265, "type": "W", "qty": Decimal("70"), "weight": Decimal("324.850")},
    {"size": 280, "type": "W", "qty": Decimal("84"), "weight": Decimal("354.730")},
    {"size": 290, "type": "W", "qty": Decimal("52"), "weight": Decimal("245.840")},
    {"size": 275, "type": "W", "qty": Decimal("20"), "weight": Decimal("98.700")},
)
_REEL_Q3 = Decimal("0.001")


def _qty(value) -> Decimal:
    """Positive packing-line qty. Ledger signs use `_signed`."""
    if value in (None, "", False):
        return ZERO
    try:
        q = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ZERO
    return q if q > 0 else ZERO


def _signed(value) -> Decimal:
    if value in (None, "", False):
        return ZERO
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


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


def parse_packing_payload(raw) -> dict[str, tuple[Decimal, Decimal]]:
    """code → (qty, weight). Accepts {code: qty} or {code: {qty, weight}}."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for code, value in raw.items():
        key = str(code or "").strip().lower()
        if not key:
            continue
        if isinstance(value, dict):
            qty = _qty(value.get("qty", value.get("quantity")))
            wt = _qty(value.get("weight", value.get("actual_weight_kg")))
        elif isinstance(value, (tuple, list)) and len(value) >= 2:
            qty = _qty(value[0])
            wt = _qty(value[1])
        else:
            qty = _qty(value)
            wt = ZERO
        if qty > 0:
            out[key] = (qty, wt)
    return out


def packing_qty_map_from_payload(payload) -> dict[str, str]:
    return {
        code: format(qty.normalize(), "f")
        for code, (qty, _wt) in parse_packing_payload(payload).items()
    }


def packing_weight_from_payload(raw) -> Decimal:
    total = ZERO
    for _code, (_qty_val, wt) in parse_packing_payload(raw).items():
        total += wt
    return total


def packing_qty_from_dispatch_line(line) -> dict[str, str]:
    cached = getattr(line, "_prefetched_objects_cache", {}).get("packing_lines")
    rows = line.packing_lines.all() if cached is not None or getattr(line, "pk", None) else []
    out = {}
    for row in rows:
        qty = _qty(row.qty)
        if qty <= 0:
            continue
        code = getattr(row.packing_material, "code", None) or ""
        if code:
            out[code] = format(qty.normalize(), "f")
    payload = getattr(line, "_packing_payload", None)
    if payload and not out:
        return packing_qty_map_from_payload(payload)
    return out


def replace_dispatch_line_packing(line, payload, *, preserve_weight=False) -> None:
    """Replace DispatchPackingLine rows from a qty map or {code: {qty, weight}}."""
    if line is None or not getattr(line, "pk", None):
        return
    parsed = {}
    if isinstance(payload, dict) and payload:
        sample = next(iter(payload.values()))
        if isinstance(sample, tuple) and len(sample) == 2:
            parsed = {
                str(code).lower(): (qty, wt)
                for code, (qty, wt) in payload.items()
                if _qty(qty) > 0
            }
        else:
            parsed = parse_packing_payload(payload)
            if not parsed:
                parsed = parse_packing_payload({
                    code: {"qty": qty, "weight": "0"}
                    for code, qty in normalize_packing_qty(payload).items()
                })
    existing_wt = {}
    if preserve_weight:
        existing_wt = {
            pl.packing_material_id: pl.actual_weight_kg
            for pl in line.packing_lines.all()
        }
    types = {t.code: t for t in PackingMaterial.objects.filter(is_active=True)}
    DispatchPackingLine.objects.filter(dispatch_line=line).delete()
    to_create = []
    for code, (qty, wt) in parsed.items():
        ptype = types.get(code)
        if ptype is None or qty <= 0:
            continue
        if preserve_weight:
            wt = existing_wt.get(ptype.pk, wt)
        to_create.append(DispatchPackingLine(
            dispatch_line=line, packing_material=ptype,
            qty=qty, actual_weight_kg=wt or ZERO,
        ))
    if to_create:
        DispatchPackingLine.objects.bulk_create(to_create)


def packing_entries(qty_map) -> list[tuple]:
    types = {t.code: t for t in PackingMaterial.objects.all()}
    out = []
    for code, (qty, wt) in parse_packing_payload(qty_map).items():
        ptype = types.get(str(code).lower())
        if ptype is None or qty <= 0:
            continue
        out.append((ptype, qty, wt))
    return out


def _packing_entries_for_line(line) -> list[tuple]:
    cached = getattr(line, "_packing_print", None)
    if cached is not None:
        return cached
    payload = getattr(line, "_packing_payload", None)
    if payload is not None and not getattr(line, "pk", None):
        return packing_entries(payload)
    if not getattr(line, "pk", None):
        return []
    out = []
    for row in line.packing_lines.select_related("packing_material").all():
        qty = _qty(row.qty)
        if qty <= 0:
            continue
        out.append((row.packing_material, qty, _qty(row.actual_weight_kg)))
    return out


def dispatch_line_print_rows(line) -> list[dict]:
    """Print cells: Item Name | UNIT | Gross WT | Nos | Wt of Pkg | Pkg | Net WT."""
    from .stock import StockQty

    product = getattr(line, "product", None)
    unit = StockQty.print_unit(product)
    name = getattr(product, "name", "") or ""
    is_kg = StockQty.is_kg(product)
    entries = _packing_entries_for_line(line)
    if is_kg:
        gross = line.weight_kg if line.weight_kg is not None else line.units
        pkg_total = sum((wt for _t, _q, wt in entries), ZERO)
        net = (gross - pkg_total) if gross is not None else line.units
        if not entries:
            return [{
                "name": name, "unit": unit, "gross": format_qty(gross),
                "nos": "", "pkg_wt": "", "pkg": "", "pkg_total": "",
                "net": format_qty(net),
            }]
        rows = []
        for i, (ptype, qty, wt) in enumerate(entries):
            unit_wt = (wt / qty) if qty > 0 and wt > 0 else ZERO
            rows.append({
                "name": name if i == 0 else "",
                "unit": unit if i == 0 else "",
                "gross": format_qty(gross) if i == 0 else "",
                "nos": format_qty(qty),
                "pkg_wt": format_qty(unit_wt) if unit_wt else "",
                "pkg": packing_full_name(ptype),
                "pkg_total": format_qty(wt) if wt else "",
                "net": format_qty(net) if i == 0 else "",
            })
        return rows
    return [{
        "name": name, "unit": unit, "gross": "",
        "nos": "", "pkg_wt": "", "pkg": "", "pkg_total": "",
        "net": format_qty(line.weight_kg) if line.weight_kg is not None else "",
    }]


def format_packing(raw) -> str:
    """Paper-style '38(W) 12(B)' from a code→qty map."""
    parts = []
    types = {t.code: t for t in PackingMaterial.objects.all()} if raw else {}
    parsed = parse_packing_payload(raw)
    items = parsed.items() if parsed else (
        (code, (_qty(value), ZERO)) for code, value in (raw or {}).items()
    )
    for code, (qty, _wt) in items:
        if qty <= 0:
            continue
        t = types.get(str(code).lower())
        label = (t.short_label if t else "") or SHORT_LABEL.get(str(code).lower(), str(code))
        shown = str(int(qty)) if qty == qty.to_integral_value() else format(qty, "f")
        parts.append(f"{shown}({label})")
    return " ".join(parts)


def format_dispatch_line_packing(line) -> str:
    return format_packing(packing_qty_from_dispatch_line(line))


def variable_code_to_type(category) -> dict:
    """Rate-sheet input code → PackingMaterial via flagged RateVariable."""
    if not category:
        return {}
    mapped = {}
    for var in category.variables.exclude(packaging_type=None).select_related("packaging_type"):
        ptype = var.packaging_type
        if ptype and ptype.is_active:
            mapped[var.code] = ptype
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


def copy_dispatch_packing_to_bill_line(dline, bline) -> None:
    """Copy DispatchPackingLine qty + weight onto the bill line. One direction only."""
    if bline is None or not getattr(bline, "pk", None):
        return
    BillPackingLine.objects.filter(bill_line=bline).delete()
    if dline is None or not getattr(dline, "pk", None):
        return
    packing = list(dline.packing_lines.all())
    to_create = []
    for pl in packing:
        qty = _qty(pl.qty)
        if qty <= 0:
            continue
        to_create.append(BillPackingLine(
            bill_id=bline.bill_id, bill_line=bline,
            packaging_type_id=pl.packing_material_id,
            qty=qty, actual_weight_kg=_qty(pl.actual_weight_kg),
        ))
    if to_create:
        BillPackingLine.objects.bulk_create(to_create)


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


def plant_qty(packing_material) -> Decimal:
    """Physical factory stock. Every row is a factory movement; may go negative."""
    agg = PackingTransaction.objects.filter(
        packing_material=packing_material,
    ).aggregate(s=Sum("quantity"))
    return agg["s"] or ZERO


def plant_weight(packing_material) -> Decimal:
    agg = PackingTransaction.objects.filter(
        packing_material=packing_material,
    ).aggregate(s=Sum("actual_weight_kg"))
    return agg["s"] or ZERO


def factory_reel_code(size, letter) -> str:
    return f"{int(size)}-{str(letter).strip().lower()}"


def ensure_factory_reels():
    """Masters for the physical reel sheet. Does not post quantities."""
    out = []
    for i, spec in enumerate(FACTORY_REEL_STOCK):
        code = factory_reel_code(spec["size"], spec["type"])
        name = f"{spec['size']} {spec['type']}"
        mat, _created = PackingMaterial.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "short_label": spec["type"],
                "sort_order": 100 + i,
                "size": spec["size"],
                "is_active": True,
            },
        )
        dirty = []
        if mat.size != spec["size"]:
            mat.size = spec["size"]
            dirty.append("size")
        if mat.short_label != spec["type"]:
            mat.short_label = spec["type"]
            dirty.append("short_label")
        if mat.name != name:
            mat.name = name
            dirty.append("name")
        if mat.sort_order != 100 + i:
            mat.sort_order = 100 + i
            dirty.append("sort_order")
        if not mat.is_active:
            mat.is_active = True
            dirty.append("is_active")
        if dirty:
            mat.save(update_fields=dirty)
        out.append(mat)
    return out


def factory_reel_rows() -> list[dict]:
    """Plant balance for the reel sheet, in sheet order."""
    codes = [factory_reel_code(spec["size"], spec["type"]) for spec in FACTORY_REEL_STOCK]
    mats = {m.code: m for m in PackingMaterial.objects.filter(code__in=codes)}
    grouped = {}
    if mats:
        grouped = {
            row["packing_material_id"]: (row["q"] or ZERO, row["w"] or ZERO)
            for row in (
                PackingTransaction.objects.filter(packing_material_id__in=[m.pk for m in mats.values()])
                .values("packing_material_id")
                .annotate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
            )
        }
    rows = []
    for spec in FACTORY_REEL_STOCK:
        mat = mats.get(factory_reel_code(spec["size"], spec["type"]))
        qty, weight = grouped.get(mat.pk, (ZERO, ZERO)) if mat is not None else (ZERO, ZERO)
        rows.append({
            "size": spec["size"],
            "type": spec["type"],
            "qty": qty,
            "weight": weight,
            "material": mat,
        })
    return rows


_REEL_SIZE_IN_NAME = re.compile(r"\d+")


def sheet_lines_for_product(name, by_size=None) -> list[dict]:
    """Sheet rows for this product. Copper 011 is size 280. Other sizes match the name."""
    if by_size is None:
        by_size = {}
        for row in factory_reel_rows():
            by_size.setdefault(row["size"], []).append(row)
    if (name or "").strip().casefold() == "copper 011":
        return list(by_size.get(280, []))
    return reels_for_product_name(name, by_size)


def reels_for_product_name(name, by_size=None) -> list[dict]:
    """Factory reels whose size appears in the product name.

    ``Copper 190/7.5`` matches 190. ``Copper 16 No.`` does not, because 16
    is not a reel size on the sheet.
    """
    if by_size is None:
        by_size = {}
        for row in factory_reel_rows():
            by_size.setdefault(row["size"], []).append(row)
    for token in _REEL_SIZE_IN_NAME.findall(name or ""):
        size = int(token)
        if size in by_size:
            return by_size[size]
    return []


# Bills and production on/after this date move the product's reel count.
# Earlier stock is the opening reel sheet, stored on one product.
REEL_MOVE_FROM = date(2026, 10, 1)


def _reel_letter(label, code) -> str:
    letter = (label or "").strip()
    if letter:
        return letter
    return (code or "").strip()


def _single_reel_owner(matches):
    """One product owns a size. The shortest name wins when it is unique."""
    if not matches:
        return None
    best = min(len(p.name or "") for p in matches)
    tied = [p for p in matches if len(p.name or "") == best]
    if len(tied) == 1:
        return tied[0]
    return None


def link_opening_reels() -> int:
    """Attach each unlinked size reel to one product id. Linked rows stay put."""
    mats = list(PackingMaterial.objects.filter(size__isnull=False, product__isnull=True))
    if not mats:
        return 0
    by_size = defaultdict(list)
    for product in Product.objects.filter(is_active=True).only("id", "name"):
        for token in _REEL_SIZE_IN_NAME.findall(product.name or ""):
            by_size[int(token)].append(product)
    linked = 0
    for mat in mats:
        owner = _single_reel_owner(by_size.get(mat.size) or [])
        if owner is None:
            continue
        mat.product_id = owner.pk
        mat.save(update_fields=["product"])
        linked += 1
    return linked


def product_reel_lines(product_ids) -> dict[int, list[dict]]:
    """product id → reel rows {type, qty}.

    Opening (through 30 Sept) is the size reel's plant balance, on the one
    product linked to that size. From 1 Oct, production reel counts add and
    bill packing on that product subtracts. This does not write the packing ledger.
    """
    ids = [pk for pk in product_ids if pk]
    if not ids:
        return {}
    link_opening_reels()
    nets = defaultdict(lambda: defaultdict(lambda: ZERO))

    mats = list(
        PackingMaterial.objects.filter(product_id__in=ids, size__isnull=False)
    )
    if mats:
        grouped = {
            row["packing_material_id"]: row["q"] or ZERO
            for row in (
                PackingTransaction.objects.filter(packing_material_id__in=[m.pk for m in mats])
                .values("packing_material_id")
                .annotate(q=Sum("quantity"))
            )
        }
        for mat in mats:
            qty = grouped.get(mat.pk, ZERO)
            if qty == 0:
                continue
            nets[mat.product_id][_reel_letter(mat.short_label, mat.code)] += qty

    for row in (
        ProductionEntryLine.objects.filter(
            product_id__in=ids,
            reel_qty__gt=0,
            entry__entry_date__gte=REEL_MOVE_FROM,
        )
        .values("product_id", "packing_material__short_label", "packing_material__code")
        .annotate(q=Sum("reel_qty"))
    ):
        letter = _reel_letter(row["packing_material__short_label"], row["packing_material__code"])
        if not letter:
            continue
        nets[row["product_id"]][letter] += Decimal(row["q"] or 0)

    for row in (
        BillPackingLine.objects.filter(
            bill__bill_date__gte=REEL_MOVE_FROM,
            bill_line__product_id__in=ids,
            bill__doc_type__in=(Bill.DocType.INVOICE, Bill.DocType.CREDIT_NOTE),
        )
        .exclude(bill__dispatch__status=Dispatch.Status.CANCELLED)
        .exclude(bill__reel_return="empty")
        .values(
            "bill_line__product_id",
            "bill__doc_type",
            "packaging_type__short_label",
            "packaging_type__code",
        )
        .annotate(q=Sum("qty"))
    ):
        letter = _reel_letter(row["packaging_type__short_label"], row["packaging_type__code"])
        if not letter:
            continue
        sign = Decimal("-1") if row["bill__doc_type"] == Bill.DocType.INVOICE else Decimal("1")
        nets[row["bill_line__product_id"]][letter] += sign * (row["q"] or ZERO)

    out = {}
    for pid, by_type in nets.items():
        lines = []
        for letter in sorted(by_type):
            qty = by_type[letter]
            if qty == 0:
                continue
            lines.append({"type": letter, "qty": qty})
        if lines:
            out[pid] = lines
    return out


def reel_count_text(qty) -> str:
    qty = qty if isinstance(qty, Decimal) else Decimal(str(qty or 0))
    if qty == qty.to_integral_value():
        return str(int(qty))
    return format(qty.normalize(), "f")


@transaction.atomic
def align_factory_reel_stock(user=None) -> int:
    """Make plant qty and weight match the physical reel sheet. Idempotent.

    Posts the difference only. Does not touch unsized packing (White / Black / Charak)
    and does not touch product stock.
    """
    note = "Factory reel count"
    mats = {m.code: m for m in ensure_factory_reels()}
    posted = 0
    for spec in FACTORY_REEL_STOCK:
        mat = mats[factory_reel_code(spec["size"], spec["type"])]
        cur_q = plant_qty(mat)
        cur_w = plant_weight(mat)
        target_q = Decimal(spec["qty"])
        target_w = Decimal(spec["weight"])
        dq = (target_q - cur_q).quantize(_REEL_Q3)
        dw = (target_w - cur_w).quantize(_REEL_Q3)
        if dq == 0 and dw == 0:
            continue
        kind = (
            PackingTransaction.TransactionType.OPENING
            if cur_q == 0 and cur_w == 0
            else PackingTransaction.TransactionType.ADJUSTMENT
        )
        PackingTransaction.objects.create(
            packing_material=mat, party=None,
            quantity=dq, actual_weight_kg=dw,
            transaction_type=kind, note=note, created_by=user,
        )
        posted += 1
    return posted


def customer_qty(party, packing_material) -> Decimal:
    """Outstanding with a customer: what left the factory to them, less returns.

    Derived from the factory rows that reference the party — a dispatch row is
    negative at the factory, so the customer owes the inverse.
    """
    if party is None:
        return ZERO
    agg = PackingTransaction.objects.filter(
        packing_material=packing_material, party=party,
    ).aggregate(s=Sum("quantity"))
    return -(agg["s"] or ZERO)


def customer_weight(party, packing_material) -> Decimal:
    """Outstanding packing weight with a customer (inverse of factory rows)."""
    if party is None:
        return ZERO
    agg = PackingTransaction.objects.filter(
        packing_material=packing_material, party=party,
    ).aggregate(s=Sum("actual_weight_kg"))
    return -(agg["s"] or ZERO)


def empty_return_cap_messages(party, totals: dict, *, credit=None) -> list[str]:
    """Reject returns above customer outstanding qty or weight.

    ``totals`` maps packing material → (qty, weight).
    ``credit`` maps material pk → (qty, weight) already posted on this slip,
    so a correction is checked against outstanding plus this slip.
    """
    credit = credit or {}
    msgs = []
    for ptype, (qty, weight) in totals.items():
        extra_qty, extra_wt = credit.get(getattr(ptype, "pk", None), (ZERO, ZERO))
        hold_qty = customer_qty(party, ptype) + _qty(extra_qty)
        hold_wt = customer_weight(party, ptype) + _qty(extra_wt)
        label = getattr(ptype, "code", ptype)
        if qty > hold_qty:
            msgs.append(
                f"Cannot return {format_qty(qty)} {label}: "
                f"customer holds {format_qty(hold_qty)}."
            )
        if weight > hold_wt:
            msgs.append(
                f"Cannot return {format_qty(weight)} kg {label}: "
                f"customer holds {format_qty(hold_wt)} kg."
            )
    return msgs


def plant_balances() -> list[dict]:
    """Per type: qty and actual weight physically at the factory.

    A retired material that still holds stock stays listed — deactivating a
    master must never hide physical balance.
    """
    grouped = {
        row["packing_material_id"]: (row["q"] or ZERO, row["w"] or ZERO)
        for row in PackingTransaction.objects.values("packing_material_id")
        .annotate(q=Sum("quantity"), w=Sum("actual_weight_kg"))
    }
    held = [pk for pk, (q, w) in grouped.items() if q or w]
    types = PackingMaterial.objects.filter(Q(is_active=True) | Q(pk__in=held))
    return [
        {"type": t, "qty": grouped.get(t.pk, (ZERO, ZERO))[0],
         "weight": grouped.get(t.pk, (ZERO, ZERO))[1]}
        for t in types
    ]


def customer_balances(party=None) -> list[dict]:
    """Outstanding packing by customer × type (qty != 0), inverse of the factory rows."""
    qs = PackingTransaction.objects.filter(party__isnull=False)
    if party is not None:
        qs = qs.filter(party=party)
    grouped = (
        qs.values("party_id", "party__name", "party__code", "packing_material_id")
        .annotate(qty=Sum("quantity"), weight=Sum("actual_weight_kg"))
        .order_by("party__name", "packing_material_id")
    )
    types = {t.pk: t for t in PackingMaterial.objects.all()}
    out = []
    for row in grouped:
        qty = -(row["qty"] or ZERO)
        if qty == 0:
            continue
        t = types.get(row["packing_material_id"])
        if t is None:
            continue
        out.append({
            "party_id": row["party_id"],
            "party_name": row["party__name"],
            "party_code": row["party__code"],
            "type": t,
            "qty": qty,
            "weight": -(row["weight"] or ZERO),
        })
    return out


def _is_reversal_note(note) -> bool:
    note = note or ""
    return (
        (note.startswith("Delete bill ") and note.endswith(" packing"))
        or (note.startswith("Cancel slip ") and note.endswith(" packing"))
    )


def _nets_zero(rows) -> bool:
    qty = sum((row["quantity"] or ZERO) for row in rows)
    wt = sum((row["actual_weight_kg"] or ZERO) for row in rows)
    return qty == 0 and wt == 0


def _rows_as_cancel_group(rows) -> list[dict]:
    out = []
    for row in rows:
        status = None
        dispatch = getattr(row, "dispatch", None)
        if dispatch is not None:
            status = dispatch.status
        out.append({
            "id": row.id,
            "quantity": row.quantity,
            "actual_weight_kg": row.actual_weight_kg,
            "note": row.note,
            "dispatch__status": status,
        })
    return out


def _live_issue_rows(all_rows, issues):
    cancelled = _cancelled_ids_for_group(_rows_as_cancel_group(all_rows))
    return [row for row in issues if row.pk not in cancelled]


def _cancelled_ids_for_group(rows) -> set[int]:
    """Cancel each delete/cancel slice that nets to zero.

    A later re-issue on the same slip stays. Cancelling the whole slip would
    hide that new issue; requiring the whole slip to net to zero left the
    old issue and its reversing adjustment on the ledger.
    """
    cancelled = set()
    start = 0
    i = 0
    n = len(rows)
    while i < n:
        if not _is_reversal_note(rows[i]["note"]):
            i += 1
            continue
        j = i + 1
        while j < n and _is_reversal_note(rows[j]["note"]):
            j += 1
        segment = rows[start:j]
        if _nets_zero(segment):
            cancelled.update(row["id"] for row in segment)
            start = j
        i = j
    if rows and rows[0].get("dispatch__status") == Dispatch.Status.CANCELLED and _nets_zero(rows):
        cancelled.update(row["id"] for row in rows)
    return cancelled


def _orphan_slip(note) -> str:
    """Slip number left on a row after the dispatch was deleted (FK set null)."""
    note = (note or "").strip()
    if note.startswith("Issue "):
        return note[6:].strip()
    if note.startswith("Cancel slip ") and note.endswith(" packing"):
        return note[len("Cancel slip "):-len(" packing")].strip()
    if note.startswith("Adjust ") and note.endswith(" packing"):
        return note[len("Adjust "):-len(" packing")].strip()
    return ""


def _orphan_cancelled_ids() -> set[int]:
    """Issue/cancel rows whose slip no longer exists. Only a zero-net pair."""
    grouped = defaultdict(list)
    for row in (
        PackingTransaction.objects.filter(dispatch__isnull=True, bill__isnull=True)
        .order_by("id")
        .values("id", "packing_material_id", "quantity", "actual_weight_kg", "note")
    ):
        slip = _orphan_slip(row["note"])
        if not slip:
            continue
        grouped[(slip, row["packing_material_id"])].append(row)
    cancelled = set()
    for group in grouped.values():
        if _nets_zero(group):
            cancelled.update(row["id"] for row in group)
    return cancelled


def reattach_orphan_issues_to_real_slip() -> int:
    """Point a deleted auto-slip's packing issue at the challan the bill kept.

    The reversing cancel row is removed so the ledger shows that challan number
    and the quantity stays issued.
    """
    Tx = PackingTransaction.TransactionType
    grouped = defaultdict(lambda: {"issue": [], "cancel": []})
    for row in PackingTransaction.objects.filter(dispatch__isnull=True, bill__isnull=True):
        slip_no = _orphan_slip(row.note)
        if not slip_no or Dispatch.objects.filter(slip_no=slip_no).exists():
            continue
        if (row.note or "").startswith("Issue "):
            grouped[slip_no]["issue"].append(row)
        elif (row.note or "").startswith("Cancel slip "):
            grouped[slip_no]["cancel"].append(row)
    fixed = 0
    for slip_no, bucket in grouped.items():
        issues = bucket["issue"]
        if not issues:
            continue
        party_id = issues[0].party_id
        slips = []
        seen = set()
        for bill in (
            Bill.objects.filter(party_id=party_id)
            .exclude(dispatch_id=None)
            .select_related("dispatch")
        ):
            slip = bill.dispatch
            if slip is None or slip.pk in seen:
                continue
            notes = slip.notes or ""
            if notes.startswith("Auto from bill") or notes.startswith(Dispatch.STUB_NOTE_PREFIX):
                continue
            if dispatch_rows(slip).filter(transaction_type=Tx.DISPATCH_ISSUE).exists():
                continue
            seen.add(slip.pk)
            slips.append(slip)
        if len(slips) != 1:
            continue
        slip = slips[0]
        for row in issues:
            row.dispatch = slip
            row.note = f"Issue {slip.slip_no}"
            row.save(update_fields=["dispatch", "note"])
        PackingTransaction.objects.filter(pk__in=[row.pk for row in bucket["cancel"]]).delete()
        fixed += 1
    return fixed


def cancelled_packing_ids() -> set[int]:
    """Packing rows undone by a deleted bill or a cancelled slip."""
    base = PackingTransaction.objects.filter(dispatch__isnull=False, bill__isnull=True)
    dispatch_ids = set(
        base.filter(
            Q(note__startswith="Delete bill ", note__endswith=" packing")
            | Q(note__startswith="Cancel slip ", note__endswith=" packing")
            | Q(dispatch__status=Dispatch.Status.CANCELLED)
        ).values_list("dispatch_id", flat=True)
    )
    cancelled = _orphan_cancelled_ids()
    if not dispatch_ids:
        return cancelled
    grouped = defaultdict(list)
    for row in (
        base.filter(dispatch_id__in=dispatch_ids)
        .order_by("id")
        .values(
            "id", "dispatch_id", "packing_material_id",
            "quantity", "actual_weight_kg", "note", "dispatch__status",
        )
    ):
        grouped[(row["dispatch_id"], row["packing_material_id"])].append(row)
    for group in grouped.values():
        cancelled |= _cancelled_ids_for_group(group)
    return cancelled


def cancelled_packing_q(ids=None):
    if ids is None:
        ids = cancelled_packing_ids()
    if not ids:
        return Q(pk__in=[])
    return Q(pk__in=list(ids))


def ledger_reason(row, cancelled=False) -> str:
    if cancelled:
        return "Cancelled"
    bill = getattr(row, "bill", None) if row.bill_id else None
    if bill is not None and bill.doc_type == Bill.DocType.CREDIT_NOTE:
        return f"Credit Note {bill.bill_no}"
    return row.get_transaction_type_display()


def party_statement(party, *, hide_cancelled=False) -> list[dict]:
    """One customer's packing movements, oldest first, balance per material.

    Rows are factory movements referencing this party: a dispatch leaves the
    factory (negative) and is Issued to them; a return comes back (positive).
    Fully reversed deleted bills and cancelled slips show as Cancelled and
    do not move the balance.
    """
    cancelled_ids = cancelled_packing_ids()
    rows = (
        PackingTransaction.objects.filter(party=party)
        .select_related("packing_material", "dispatch", "empty_return", "bill")
        .order_by("created_at", "id")
    )
    running = defaultdict(lambda: [ZERO, ZERO])
    out = []
    for row in rows:
        cancelled = row.pk in cancelled_ids
        if hide_cancelled and cancelled:
            continue
        bal = running[row.packing_material_id]
        if not cancelled:
            bal[0] -= row.quantity
            bal[1] -= row.actual_weight_kg
        issued = row.quantity < 0 or (row.quantity == 0 and row.actual_weight_kg < 0)
        out.append({
            "when": ledger_when(row),
            "type": row.packing_material,
            "dispatch": row.dispatch,
            "empty_return": row.empty_return,
            "bill": row.bill,
            "reason": ledger_reason(row, cancelled),
            "issued_qty": -row.quantity if issued else None,
            "issued_wt": -row.actual_weight_kg if row.actual_weight_kg < 0 else None,
            "returned_qty": row.quantity if not issued else None,
            "returned_wt": row.actual_weight_kg if row.actual_weight_kg > 0 else None,
            "balance_qty": bal[0],
            "balance_wt": bal[1],
            "note": row.note,
            "cancelled": cancelled,
        })
    return out


def _totals_from_dispatch(dispatch) -> dict:
    """packing_material → (qty, weight) issued on this slip."""
    totals = defaultdict(lambda: [ZERO, ZERO])
    lines = dispatch.lines.prefetch_related("packing_lines__packing_material")
    for line in lines:
        for row in line.packing_lines.all():
            qty = _qty(row.qty)
            wt = _qty(row.actual_weight_kg)
            if qty <= 0:
                continue
            totals[row.packing_material][0] += qty
            totals[row.packing_material][1] += wt
    return {t: (q, w) for t, (q, w) in totals.items() if q > 0}


def dispatch_ledger_when(dispatch):
    """Slip date, not the later packing-adjust / gate clock."""
    return getattr(dispatch, "created_at", None)


def empty_return_ledger_when(empty_return):
    return local_noon(getattr(empty_return, "return_date", None))


def ledger_when(row):
    """Date shown on packing ledger: related document date, else row stamp."""
    if row.bill_id and getattr(row, "bill", None):
        when = local_noon(getattr(row.bill, "bill_date", None))
        if when is not None:
            return when
    if row.dispatch_id and getattr(row, "dispatch", None):
        when = dispatch_ledger_when(row.dispatch)
        if when is not None:
            return when
    if row.empty_return_id and getattr(row, "empty_return", None):
        when = empty_return_ledger_when(row.empty_return)
        if when is not None:
            return when
    if row.purchase_id and getattr(row, "purchase", None):
        when = local_noon(getattr(row.purchase, "purchase_date", None))
        if when is not None:
            return when
    if row.bill_id and getattr(row, "bill", None):
        when = local_noon(getattr(row.bill, "bill_date", None))
        if when is not None:
            return when
    return row.created_at


def _stamp_created(pks, when):
    if when is None or not pks:
        return
    PackingTransaction.objects.filter(pk__in=list(pks)).update(created_at=when)


def _create_movement(dispatch, ptype, qty, weight, txn_type, note, user,
                     party=None, bill=None, empty_return=None):
    """One physical factory row. qty/weight are factory-signed: out is negative.

    ``party`` is a reference only — it never becomes a second stock account;
    customer outstanding is derived from it in ``customer_qty``.
    """
    acct = party if party is not None else (dispatch.party if dispatch is not None else None)
    row = PackingTransaction.objects.create(
        packing_material=ptype, party=acct,
        quantity=qty, actual_weight_kg=weight,
        transaction_type=txn_type, dispatch=dispatch, bill=bill,
        empty_return=empty_return, created_by=user, note=note,
    )
    return [row.pk]


def dispatch_rows(dispatch):
    """Packing rows owned by this slip. Credit-note reversals (bill set) are not."""
    return PackingTransaction.objects.filter(dispatch=dispatch, bill__isnull=True)


def _posted_by_material(rows) -> dict:
    posted = defaultdict(lambda: [ZERO, ZERO])
    for row in rows:
        posted[row.packing_material_id][0] += row.quantity
        posted[row.packing_material_id][1] += row.actual_weight_kg
    return posted


@transaction.atomic
def post_dispatch_issue(dispatch, user=None) -> bool:
    Tx = PackingTransaction.TransactionType
    if dispatch_rows(dispatch).filter(transaction_type=Tx.DISPATCH_ISSUE).exists():
        return False
    totals = _totals_from_dispatch(dispatch)
    created = []
    note = f"Issue {dispatch.slip_no}"
    for ptype, (qty, weight) in totals.items():
        created.extend(_create_movement(
            dispatch, ptype, -qty, -weight, Tx.DISPATCH_ISSUE, note, user,
        ))
    _stamp_created(created, dispatch_ledger_when(dispatch))
    return bool(totals)


@transaction.atomic
def reverse_dispatch_issue(dispatch, user=None, *, note=None) -> bool:
    """Undo still-outstanding packing on this slip. Never reverse more than
    the customer currently holds — a later empty return already brought
    some or all of it back.
    """
    Tx = PackingTransaction.TransactionType
    note = note or f"Cancel slip {dispatch.slip_no} packing"
    if dispatch_rows(dispatch).filter(
        transaction_type=Tx.ADJUSTMENT, note=note,
    ).exists():
        return False
    rows = list(dispatch_rows(dispatch).select_related("packing_material"))
    if not rows:
        return False
    types = {row.packing_material_id: row.packing_material for row in rows}
    party = dispatch.party
    created = []
    for pid, (qty, weight) in _posted_by_material(rows).items():
        issued_qty = max(-qty, ZERO)
        issued_wt = max(-weight, ZERO)
        if issued_qty == 0 and issued_wt == 0:
            continue
        ptype = types[pid]
        hold_qty = max(customer_qty(party, ptype), ZERO)
        hold_wt = max(customer_weight(party, ptype), ZERO)
        rev_qty = min(issued_qty, hold_qty)
        rev_wt = min(issued_wt, hold_wt)
        if rev_qty == 0 and rev_wt == 0:
            continue
        created.extend(_create_movement(
            dispatch, ptype, rev_qty, rev_wt, Tx.ADJUSTMENT, note, user,
        ))
    _stamp_created(created, dispatch_ledger_when(dispatch))
    return bool(created)


def align_dispatch_ledger(dispatch, when):
    dispatch_rows(dispatch).update(created_at=when)


@transaction.atomic
def sync_dispatch_issue(dispatch, user=None, *, reissue=True) -> bool:
    """Rewrite live packing ISSUE rows to the slip qty. No extra Adjust line.

    ``reissue=False`` (data fold): collapse extras only. Do not post a new
    Issue on a slip whose bill was deleted.
    """
    Tx = PackingTransaction.TransactionType
    desired = _totals_from_dispatch(dispatch)
    when = dispatch_ledger_when(dispatch)
    changed = False
    adjust_note = f"Adjust {dispatch.slip_no} packing"
    for row in list(
        dispatch_rows(dispatch).filter(transaction_type=Tx.ADJUSTMENT, note=adjust_note)
    ):
        row.delete()
        changed = True

    all_by_mid = defaultdict(list)
    issues_by_mid = defaultdict(list)
    for row in (
        dispatch_rows(dispatch)
        .select_related("packing_material", "dispatch")
        .order_by("id")
    ):
        all_by_mid[row.packing_material_id].append(row)
        if row.transaction_type == Tx.DISPATCH_ISSUE:
            issues_by_mid[row.packing_material_id].append(row)

    created = []
    issue_note = f"Issue {dispatch.slip_no}"
    posted = _posted_by_material(dispatch_rows(dispatch))
    for ptype, (qty, weight) in desired.items():
        want_qty, want_wt = -_qty(qty), -_qty(weight)
        group = all_by_mid.get(ptype.pk, [])
        rows = issues_by_mid.pop(ptype.pk, [])
        others = [r for r in group if r.transaction_type != Tx.DISPATCH_ISSUE]
        if others:
            live = _live_issue_rows(group, rows)
            have_qty, have_wt = posted.get(ptype.pk, [ZERO, ZERO])
            if live:
                row = live[0]
                if _signed(row.quantity) != want_qty or _signed(row.actual_weight_kg) != want_wt:
                    row.quantity = want_qty
                    row.actual_weight_kg = want_wt
                    row.save(update_fields=["quantity", "actual_weight_kg"])
                    changed = True
                for extra in live[1:]:
                    extra.delete()
                    changed = True
            elif reissue and (
                _signed(have_qty) != want_qty or _signed(have_wt) != want_wt
            ):
                created.extend(_create_movement(
                    dispatch, ptype,
                    want_qty - _signed(have_qty),
                    want_wt - _signed(have_wt),
                    Tx.DISPATCH_ISSUE, issue_note, user,
                ))
                changed = True
            continue
        if not rows:
            created.extend(_create_movement(
                dispatch, ptype, want_qty, want_wt, Tx.DISPATCH_ISSUE, issue_note, user,
            ))
            changed = True
            continue
        row = rows[0]
        if _signed(row.quantity) != want_qty or _signed(row.actual_weight_kg) != want_wt:
            row.quantity = want_qty
            row.actual_weight_kg = want_wt
            row.save(update_fields=["quantity", "actual_weight_kg"])
            changed = True
        for extra in rows[1:]:
            extra.delete()
            changed = True
    for leftover in issues_by_mid.values():
        mid = leftover[0].packing_material_id
        group = all_by_mid.get(mid, leftover)
        live = _live_issue_rows(group, leftover)
        for row in live:
            row.delete()
            changed = True
    if created:
        _stamp_created(created, when)
    if changed:
        align_dispatch_ledger(dispatch, when)
    return changed


def fold_dispatch_packing_issues() -> int:
    """Fold leftover Adjust-packing rows into the original Issue on gated slips."""
    n = 0
    slips = Dispatch.objects.filter(gated_at__isnull=False).exclude(
        status=Dispatch.Status.CANCELLED,
    )
    for slip in slips:
        if sync_dispatch_issue(slip):
            n += 1
    return n


def fold_duplicate_dispatch_issues() -> int:
    """One live Issue per material. Unbilled slips with a delete-bill reverse
    keep that cancelled pair only — do not re-issue packing 0083 invented.
    """
    n = 0
    slips = Dispatch.objects.filter(gated_at__isnull=False).exclude(
        status=Dispatch.Status.CANCELLED,
    ).select_related("party")
    for slip in slips:
        billed = slip.is_billed
        if sync_dispatch_issue(slip, reissue=False):
            n += 1
        if billed:
            continue
        Tx = PackingTransaction.TransactionType
        by_mid = defaultdict(list)
        for row in (
            dispatch_rows(slip).select_related("dispatch").order_by("id")
        ):
            by_mid[row.packing_material_id].append(row)
        dropped = False
        for group in by_mid.values():
            issues = [r for r in group if r.transaction_type == Tx.DISPATCH_ISSUE]
            for row in _live_issue_rows(group, issues):
                row.delete()
                dropped = True
        if dropped:
            n += 1
            align_dispatch_ledger(slip, dispatch_ledger_when(slip))
    return n


def _credit_packing_note(bill):
    return f"Credit note {bill.bill_no}"


def _totals_from_bill_packing(bill) -> dict:
    totals = defaultdict(lambda: [ZERO, ZERO])
    rows = BillPackingLine.objects.filter(bill=bill).select_related("packaging_type")
    for row in rows:
        qty = _qty(row.qty)
        if qty <= 0:
            continue
        wt = row.actual_weight_kg or ZERO
        totals[row.packaging_type][0] += qty
        totals[row.packaging_type][1] += wt
    return {t: (q, w) for t, (q, w) in totals.items() if q > 0}


def _credit_packing_posted(bill):
    return _posted_by_material(PackingTransaction.objects.filter(bill=bill))


@transaction.atomic
def copy_return_packing_from_original(bill) -> None:
    """Seed a credit note's packing snapshot from the bill it is raised against.

    Per line, the original bill line's packing qty AND weight are pro-rated by the
    returned units — neither value is ever derived from the other.
    """
    original = getattr(bill, "against_bill", None)
    if original is None:
        return
    by_product = {}
    for bl in original.lines.filter(product__isnull=False).prefetch_related("packing_items"):
        rows = [r for r in bl.packing_items.all() if _qty(r.qty) > 0]
        if rows:
            by_product.setdefault(bl.product_id, []).append((bl.units or ZERO, rows))
    for line in bill.lines.filter(product__isnull=False):
        if line.packing_items.exists():
            continue
        bucket = by_product.get(line.product_id)
        if not bucket:
            continue
        orig_units, rows = bucket[0]
        share = ZERO if not orig_units else min(
            Decimal("1"), (_qty(line.units) / orig_units),
        )
        if share <= 0:
            continue
        BillPackingLine.objects.bulk_create([
            BillPackingLine(
                bill=bill, bill_line=line, packaging_type=r.packaging_type,
                qty=(_qty(r.qty) * share).quantize(Decimal("0.001")),
                actual_weight_kg=(_qty(r.actual_weight_kg) * share).quantize(Decimal("0.001")),
            )
            for r in rows
        ])


@transaction.atomic
def sync_return_packing(bill, user=None, *, desired=None) -> bool:
    """Align the factory ledger with a credit note's packing snapshot. Idempotent.

    One positive row per material, owned by the note: party, date and note
    number always follow the note, and a modify rewrites that row in place.
    The row carries no slip, so the ledger links and dates it by the note.
    """
    if not bill.affects_stock_in:
        return False
    Tx = PackingTransaction.TransactionType
    if desired is None:
        desired = _totals_from_bill_packing(bill)
    desired_by_id = {t.pk: (t, q, w) for t, (q, w) in desired.items()}
    by_mid = defaultdict(list)
    for row in PackingTransaction.objects.filter(bill=bill).order_by("id"):
        by_mid[row.packing_material_id].append(row)
    note = _credit_packing_note(bill)
    when = local_noon(getattr(bill, "bill_date", None))
    changed = False
    for pid in set(desired_by_id) | set(by_mid):
        rows = by_mid.get(pid, [])
        if pid not in desired_by_id:
            PackingTransaction.objects.filter(pk__in=[r.pk for r in rows]).delete()
            changed = True
            continue
        ptype, want_qty, want_wt = desired_by_id[pid]
        if getattr(bill, "reel_return", "") == "empty":
            have_qty = sum(
                (r.quantity for r in rows if r.party_id == bill.party_id), ZERO,
            )
            if want_qty > have_qty:
                msgs = empty_return_cap_messages(
                    bill.party, {ptype: (want_qty, ZERO)},
                    credit={ptype.pk: (have_qty, ZERO)},
                )
                if msgs:
                    raise ValidationError(msgs)
        if not rows:
            pks = _create_movement(
                None, ptype, want_qty, want_wt, Tx.ADJUSTMENT, note, user,
                party=bill.party, bill=bill,
            )
            _stamp_created(pks, when)
            changed = True
            continue
        row, extras = rows[0], rows[1:]
        if extras:
            PackingTransaction.objects.filter(pk__in=[r.pk for r in extras]).delete()
            changed = True
        fields = {
            "quantity": want_qty, "actual_weight_kg": want_wt,
            "party_id": bill.party_id, "dispatch_id": None,
            "note": note, "transaction_type": Tx.ADJUSTMENT,
        }
        if when is not None:
            fields["created_at"] = when
        dirty = [k for k, v in fields.items() if getattr(row, k) != v]
        if dirty:
            PackingTransaction.objects.filter(pk=row.pk).update(**{k: fields[k] for k in dirty})
            changed = True
    return changed


@transaction.atomic
def reverse_bill_packing(bill, user=None) -> bool:
    """Undo packing posted for this bill.

    Credit note: invert this note's packing txs.
    Invoice: invert still-open packing on the linked dispatch.
    """
    if bill.affects_stock_in:
        return sync_return_packing(bill, user=user, desired={})
    if bill.dispatch_id:
        return reverse_dispatch_issue(
            bill.dispatch, user=user,
            note=f"Delete bill {bill.bill_no} packing",
        )
    return False


@transaction.atomic
def post_empty_return(empty_return, user=None) -> bool:
    """Empties physically come back: one positive factory row per material.

    A later save rewrites those rows. Qty and weight cannot exceed what the
    customer still holds, plus what this slip already posted.
    """
    Tx = PackingTransaction.TransactionType
    lines = list(empty_return.lines.select_related("packaging_type"))
    totals = defaultdict(lambda: [ZERO, ZERO])
    for line in lines:
        qty = _qty(line.qty)
        if qty <= 0:
            continue
        totals[line.packaging_type][0] += qty
        totals[line.packaging_type][1] += _qty(line.actual_weight_kg)
    existing = list(
        PackingTransaction.objects.filter(empty_return=empty_return)
        .select_related("packing_material")
        .order_by("id")
    )
    credit = defaultdict(lambda: [ZERO, ZERO])
    for row in existing:
        if row.party_id != empty_return.party_id:
            continue
        credit[row.packing_material_id][0] += _qty(row.quantity)
        credit[row.packing_material_id][1] += _qty(row.actual_weight_kg)
    msgs = empty_return_cap_messages(empty_return.party, totals, credit=credit)
    if msgs:
        raise ValidationError(msgs)
    by_mid = defaultdict(list)
    for row in existing:
        by_mid[row.packing_material_id].append(row)
    note = f"Return {empty_return.slip_no}"
    created = []
    for ptype, (qty, weight) in totals.items():
        rows = by_mid.pop(ptype.pk, [])
        if rows:
            row = rows[0]
            row.quantity = qty
            row.actual_weight_kg = weight
            row.party = empty_return.party
            row.note = note
            row.transaction_type = Tx.EMPTY_RETURN
            row.save(update_fields=[
                "quantity", "actual_weight_kg", "party", "note", "transaction_type",
            ])
            for extra in rows[1:]:
                extra.delete()
        else:
            created.extend(_create_movement(
                None, ptype, qty, weight, Tx.EMPTY_RETURN, note, user,
                party=empty_return.party, empty_return=empty_return,
            ))
    for leftover in by_mid.values():
        for row in leftover:
            row.delete()
    when = empty_return_ledger_when(empty_return)
    if when is not None:
        _stamp_created(created, when)
        PackingTransaction.objects.filter(empty_return=empty_return).update(created_at=when)
    return bool(totals) or bool(existing)


@transaction.atomic
def save_bill_line_packing(bill_line, payload) -> None:
    """Write BillPackingLine rows from a bill-line packing payload.

    Only a bill typed without a slip enters packing here. ``weight`` in the
    payload is the total kg for that material (NOS × weight of one unit).
    """
    if bill_line is None or not getattr(bill_line, "pk", None):
        return
    BillPackingLine.objects.filter(bill_line=bill_line).delete()
    materials = {m.code: m for m in PackingMaterial.objects.filter(is_active=True)}
    rows = []
    for code, (qty, wt) in parse_packing_payload(payload).items():
        material = materials.get(code)
        if material is None or qty <= 0:
            continue
        rows.append(BillPackingLine(
            bill_id=bill_line.bill_id, bill_line=bill_line,
            packaging_type=material, qty=qty, actual_weight_kg=wt,
        ))
    if rows:
        BillPackingLine.objects.bulk_create(rows)
