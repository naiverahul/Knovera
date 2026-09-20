"""Packing-style Detailed Report for Customer (sales) and Supplier (purchase).

Columns match the mill bill row:
No.  Bill and Product  Packing Material  NOS  GW (kg)  NW (kg)
Rod Rate  Drawing  Bunching  Total Rate  Drawing ₹  Bunching ₹
Other Charges  To Value

NOS is packing count (bill packing lines, else rate-calc reel/pcs).
Drawing and bunching are per-kg add-ons stored on the line; money columns
are rate × net kg so drawing/bunching income can be totaled.
Other charges are bill-level (freight, bilti, …) and listed once under
that bill; tax-flagged charge rows stay out.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .models import Bill, BillLine, Purchase, PurchaseLine

ZERO = Decimal("0")
M2 = Decimal("0.01")

GW_CODES = ("gross_weight", "gross_wt", "gross")
NW_CODES = ("net_weight", "net_wt", "net")
ROD_CODES = ("rod_rate", "rod", "rb")
DRAW_CODES = ("drawing", "drawing_cost", "draw")
BUNCH_CODES = ("bunching", "bunch", "bunching_cost")
PCS_CODES = (
    "reels_sr", "reels_br", "no_of_reels", "no_of_black_reels", "no_of_charak",
    "white_qty", "white_count", "black_qty", "black_count",
    "charak_qty", "charak_count",
    "pcs", "qty_pcs", "qty_nos", "no_of_pcs", "pieces",
)
PCS_UNITS = {"nos", "pcs", "pc", "no"}


def money(v) -> Decimal:
    if v is None:
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(M2)


def to_dec(v):
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None


def calc_values(calc: dict | None) -> dict:
    """Inputs first, formula results overlay so net_weight is computed."""
    calc = calc or {}
    out = {}
    for key, val in (calc.get("inputs") or {}).items():
        d = to_dec(val)
        if d is not None:
            out[key] = d
    for row in calc.get("results") or []:
        code = row.get("code")
        if not code:
            continue
        d = to_dec(row.get("value"))
        if d is not None:
            out[code] = d
    return out


def _first(values: dict, codes) -> Decimal | None:
    for code in codes:
        if code in values:
            return values[code]
    return None


def packing_pcs_codes() -> set[str]:
    return set(PCS_CODES)


def _packing_items(line):
    if not isinstance(line, BillLine):
        return []
    items = getattr(line, "_prefetched_objects_cache", {}).get("packing_items")
    if items is None:
        items = line.packing_items.all()
    return items


def nos_from_packing(line) -> Decimal | None:
    total = sum((item.qty for item in _packing_items(line) if item.qty), ZERO)
    return total if total else None


def packing_weight(line) -> Decimal:
    return sum((item.actual_weight_kg or ZERO for item in _packing_items(line)), ZERO)


def billed_qty(line):
    return to_dec(getattr(line, "units", None)) or to_dec(getattr(line, "qty", None))


def pcs_from_calc(values: dict, calc: dict | None) -> Decimal | None:
    total = ZERO
    found = False
    for code in packing_pcs_codes():
        if code in values:
            total += values[code]
            found = True
    if found and total != 0:
        return total
    for row in (calc or {}).get("results") or []:
        unit = (row.get("unit") or "").strip().lower()
        code = row.get("code") or ""
        if unit in PCS_UNITS and code not in GW_CODES + NW_CODES:
            d = to_dec(row.get("value"))
            if d:
                total += d
                found = True
    if found and total != 0:
        return total
    return None


def fmt_num(v: Decimal | None, places=3) -> str:
    if v is None:
        return ""
    q = v.quantize(Decimal(10) ** -places)
    s = f"{q:f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def fmt_rod(v: Decimal | None) -> str:
    if v is None:
        return ""
    if v == v.to_integral_value():
        return str(int(v))
    return fmt_num(v, 2)


def no_label(doc_no: str) -> str:
    nums = re.findall(r"\d+", doc_no or "")
    if not nums:
        return doc_no or "—"
    n = int(nums[-1])
    return f"({n:02d})" if n < 100 else f"({n})"


def rod_rate_lines(values: dict, line, processing_rate=None) -> list[str]:
    comps = list(getattr(line, "component_rows", None) or [])
    if comps and len(comps) > 1:
        return [f"{fmt_rod(c['rate'])} x {fmt_num(c['factor'], 3)}kg" for c in comps]
    rod = _first(values, ROD_CODES)
    if rod is not None:
        return [fmt_rod(rod)]
    rate = getattr(line, "rate", None)
    if rate is not None:
        process = processing_rate or ZERO
        return [fmt_rod(Decimal(str(rate)) - process)]
    return [""]


def _code_rate_found(values, calc, codes):
    found = _first(values, codes)
    if found is not None:
        return found
    for row in (calc or {}).get("results") or []:
        if row.get("code") in codes:
            value = to_dec(row.get("value"))
            if value is not None:
                return value
    return None


def _code_rate(values, calc, codes):
    found = _code_rate_found(values, calc, codes)
    return found if found is not None else ZERO


def sibling_processing(voucher, line):
    """Drawing/bunching from another same-product line on this voucher.

    FIFO split slices stored no mill snapshot, so those add-ons never
    landed on the row. A later mill line on the same bill still has them.
    """
    product_id = getattr(line, "product_id", None)
    manager = getattr(voucher, "lines", None)
    if manager is None:
        return None, None
    cache = getattr(voucher, "_prefetched_objects_cache", None) or {}
    items = cache.get("lines")
    if items is None:
        items = manager.all()
    for other in items:
        if other.pk == getattr(line, "pk", None):
            continue
        if product_id and other.product_id != product_id:
            continue
        other_calc = getattr(other, "rate_calc", None) or {}
        if not other_calc:
            continue
        other_values = calc_values(other_calc)
        draw = _code_rate_found(other_values, other_calc, DRAW_CODES)
        bunch = _code_rate_found(other_values, other_calc, BUNCH_CODES)
        if draw is None and bunch is None:
            continue
        return draw or ZERO, bunch or ZERO
    return None, None


def drawing_rate(calc, values):
    return _code_rate(values, calc, DRAW_CODES)


def bunching_rate(calc, values):
    return _code_rate(values, calc, BUNCH_CODES)


def processing_rate(calc, values):
    """Legacy sum — drawing + bunching. Prefer the split fields."""
    return drawing_rate(calc, values) + bunching_rate(calc, values)


def packing_material(line, calc) -> str:
    """Packing type names only. Count lives in NOS."""
    names = []
    if isinstance(line, BillLine):
        items = getattr(line, "_prefetched_objects_cache", {}).get("packing_items")
        if items is None:
            items = line.packing_items.select_related("packaging_type").all()
        items = sorted(items, key=lambda x: (x.packaging_type.sort_order, x.packaging_type.name))
        names = [item.packaging_type.name for item in items if item.qty]
        if names:
            return ", ".join(names)
    for row in (calc or {}).get("results") or []:
        value = to_dec(row.get("value"))
        if row.get("is_packing") and value:
            name = (row.get("packing_name") or row.get("name") or "").strip()
            if name:
                names.append(name)
    return ", ".join(names)


def size_of(line) -> str:
    product = getattr(line, "product", None)
    if product is not None and product.name:
        return product.name
    return (getattr(line, "description", None) or "").strip()


def charge_rows(voucher) -> list[dict]:
    """Non-tax other-charge rows on a bill or purchase."""
    cache = getattr(voucher, "_prefetched_objects_cache", None) or {}
    items = cache.get("charges")
    if items is None:
        manager = getattr(voucher, "charges", None)
        if manager is None:
            return []
        items = manager.select_related("charge_account").all()
    out = []
    for ch in items:
        if getattr(ch, "is_tax_line", False):
            continue
        acct = getattr(ch, "charge_account", None)
        name = (acct.name if acct is not None else "") or ""
        amount = money(ch.amount)
        signed = money(ch.signed_amount)
        if not amount and not signed:
            continue
        out.append({
            "name": name,
            "add_less": ch.add_less,
            "amount": amount,
            "signed": signed,
        })
    return out


def other_charges_of(voucher, charges=None) -> Decimal:
    stored = money(
        (getattr(voucher, "other_charges_bt", None) or ZERO)
        + (getattr(voucher, "other_charges_at", None) or ZERO)
    )
    if stored:
        return stored
    charges = charge_rows(voucher) if charges is None else charges
    return money(sum((c["signed"] for c in charges), ZERO))


def charges_label(charges) -> str:
    parts = []
    for c in charges:
        verb = "Less" if c["add_less"] == "less" else "Add"
        parts.append(f"{verb} {c['name']} {c['signed']}")
    return "; ".join(parts)


def _line_row(*, doc_no, date, party, line, voucher, voucher_kind, url_name):
    calc = getattr(line, "rate_calc", None) or {}
    values = calc_values(calc)
    gw = _first(values, GW_CODES)
    nw = _first(values, NW_CODES)
    billed = billed_qty(line)
    if nw is None:
        nw = billed
    if gw is None and nw is not None:
        gw = nw + packing_weight(line)
    pcs = nos_from_packing(line) or pcs_from_calc(values, calc)
    draw = _code_rate_found(values, calc, DRAW_CODES)
    bunch = _code_rate_found(values, calc, BUNCH_CODES)
    if draw is None and bunch is None:
        inferred = sibling_processing(voucher, line)
        if inferred != (None, None):
            draw, bunch = inferred
    draw = draw or ZERO
    bunch = bunch or ZERO
    process_rate = draw + bunch
    qty = nw if nw is not None else ZERO
    rod = _first(values, ROD_CODES)
    if rod is None:
        comps = list(getattr(line, "component_rows", None) or [])
        if not comps:
            billed = to_dec(getattr(line, "rate", None))
            if billed is not None:
                rod = billed - process_rate
    rod = rod if rod is not None else ZERO
    total_rate = rod + process_rate
    amount = line.amount
    charges = charge_rows(voucher)
    return {
        "no": no_label(doc_no),
        "doc_no": doc_no,
        "date": date,
        "party": party,
        "size": size_of(line),
        "packing_material": packing_material(line, calc),
        "pcs": pcs,
        "gw": gw,
        "nw": nw,
        "rb_lines": rod_rate_lines(values, line, process_rate),
        "rod_rate": rod,
        "drawing_rate": draw,
        "bunching_rate": bunch,
        "processing_rate": process_rate,
        "total_rate": total_rate,
        "drawing_value": money(draw * qty),
        "bunching_value": money(bunch * qty),
        "other_charges": other_charges_of(voucher, charges),
        "charges": charges,
        "charges_label": charges_label(charges),
        "value": money(amount),
        "voucher": voucher,
        "voucher_kind": voucher_kind,
        "url_name": url_name,
    }


def totals_of(rows, groups=None) -> dict:
    gw = nw = pcs = value = ZERO
    draw_amt = bunch_amt = rod_amt = ZERO
    for r in rows:
        if r["pcs"] is not None:
            pcs += r["pcs"]
        if r["gw"] is not None:
            gw += r["gw"]
        qty = r["nw"] if r["nw"] is not None else ZERO
        if r["nw"] is not None:
            nw += r["nw"]
        value += r["value"] or ZERO
        draw_amt += r.get("drawing_value") or ZERO
        bunch_amt += r.get("bunching_value") or ZERO
        rod_amt += money((r.get("rod_rate") or ZERO) * qty)
    other = ZERO
    if groups is not None:
        other = sum((g.get("other_charges") or ZERO) for g in groups)
    return {
        "pcs": pcs,
        "gw": gw,
        "nw": nw,
        "value": value,
        "drawing_value": draw_amt,
        "bunching_value": bunch_amt,
        "other_charges": other,
        "rod_rate": (rod_amt / nw) if nw else ZERO,
        "drawing_rate": (draw_amt / nw) if nw else ZERO,
        "bunching_rate": (bunch_amt / nw) if nw else ZERO,
        "total_rate": ((rod_amt + draw_amt + bunch_amt) / nw) if nw else ZERO,
    }


def customer_rows(date_from, date_to, party=None):
    qs = (
        BillLine.objects.select_related("bill", "bill__party", "product")
        .prefetch_related(
            "packing_items__packaging_type",
            "bill__charges__charge_account",
            "bill__lines",
        )
        .filter(
            bill__bill_date__gte=date_from,
            bill__bill_date__lte=date_to,
            bill__doc_type=Bill.DocType.INVOICE,
        )
        .order_by("bill__bill_date", "bill__bill_no", "bill_id", "sort_order", "id")
    )
    if party is not None:
        qs = qs.filter(bill__party=party)
    qs = qs[:300]
    rows = []
    for line in qs:
        bill = line.bill
        rows.append(_line_row(
            doc_no=bill.bill_no, date=bill.bill_date, party=bill.party,
            line=line, voucher=bill, voucher_kind="bill", url_name="bill-edit",
        ))
    return rows


def supplier_rows(date_from, date_to, party=None):
    qs = (
        PurchaseLine.objects.select_related("purchase", "purchase__party", "product")
        .prefetch_related("purchase__charges__charge_account", "purchase__lines")
        .filter(
            purchase__purchase_date__gte=date_from,
            purchase__purchase_date__lte=date_to,
            purchase__doc_type=Purchase.DocType.INVOICE,
        )
        .order_by("purchase__purchase_date", "purchase__purchase_no", "purchase_id", "id")
    )
    if party is not None:
        qs = qs.filter(purchase__party=party)
    qs = qs[:300]
    rows = []
    for line in qs:
        purchase = line.purchase
        doc = purchase.supplier_bill_no or purchase.purchase_no
        rows.append(_line_row(
            doc_no=doc, date=purchase.purchase_date, party=purchase.party,
            line=line, voucher=purchase, voucher_kind="purchase", url_name="purchase-edit",
        ))
    return rows


def group_rows(rows):
    """Consecutive rows sharing party+doc_no stay together under one header."""
    groups = []
    current = None
    key = None
    for r in rows:
        k = (r["party"].pk, r["doc_no"], r["date"])
        if k != key:
            charges = r.get("charges")
            if charges is None:
                charges = charge_rows(r["voucher"])
            current = {
                "party": r["party"],
                "doc_no": r["doc_no"],
                "date": r["date"],
                "voucher": r["voucher"],
                "voucher_kind": r["voucher_kind"],
                "url_name": r["url_name"],
                "charges": charges,
                "other_charges": r.get("other_charges"),
                "charges_label": r.get("charges_label") or charges_label(charges),
                "rows": [],
            }
            if current["other_charges"] is None:
                current["other_charges"] = other_charges_of(r["voucher"], charges)
            groups.append(current)
            key = k
        current["rows"].append(r)
    for g in groups:
        g["totals"] = totals_of(g["rows"])
        g["totals"]["other_charges"] = g.get("other_charges") or ZERO
    return groups
