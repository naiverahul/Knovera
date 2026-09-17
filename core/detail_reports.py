"""Packing-style Detailed Report for Customer (sales) and Supplier (purchase).

Columns match mill packing lists:
No.  Bill and Product  Packing Material  Qty/PCS  GW (kg)  NW (kg)
Rod Rate  Processing / Drawing Rate  To Value

Gross and net weight come from the voucher line rate snapshot on the bill /
purchase — never from dispatch weighment.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .models import Bill, BillLine, PackagingType, Purchase, PurchaseLine

ZERO = Decimal("0")
M2 = Decimal("0.01")

GW_CODES = ("gross_weight", "gross_wt", "gross")
NW_CODES = ("net_weight", "net_wt", "net")
ROD_CODES = ("rod_rate", "rod", "rb")
DRAW_CODES = ("drawing", "drawing_cost", "draw")
PCS_CODES = (
    "reels_sr", "reels_br", "no_of_reels", "no_of_black_reels", "no_of_charak",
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
    codes = set(PCS_CODES)
    for raw in PackagingType.objects.filter(is_active=True).values_list("rate_qty_code", flat=True):
        if raw:
            codes.add(raw)
    return codes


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
    if rate is not None and processing_rate is None:
        return [fmt_rod(Decimal(str(rate)))]
    return [""]


def processing_rate(calc, values):
    total = ZERO
    found = False
    for row in (calc or {}).get("results") or []:
        if not row.get("is_processing_cost"):
            continue
        value = to_dec(row.get("value"))
        if value is None:
            continue
        total += value
        found = True
    if found:
        return total
    return _first(values, DRAW_CODES)


def packing_material(line, calc) -> str:
    """Packing type names only. Qty lives in Qty/PCS."""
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


def _line_row(*, doc_no, date, party, line, voucher, voucher_kind, url_name):
    calc = getattr(line, "rate_calc", None) or {}
    values = calc_values(calc)
    gw = _first(values, GW_CODES)
    nw = _first(values, NW_CODES)
    pcs = pcs_from_calc(values, calc)
    process_rate = processing_rate(calc, values)
    amount = line.amount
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
        "processing_rate": process_rate,
        "value": money(amount),
        "voucher": voucher,
        "voucher_kind": voucher_kind,
        "url_name": url_name,
    }


def totals_of(rows) -> dict:
    gw = nw = pcs = value = ZERO
    for r in rows:
        if r["pcs"] is not None:
            pcs += r["pcs"]
        if r["gw"] is not None:
            gw += r["gw"]
        if r["nw"] is not None:
            nw += r["nw"]
        value += r["value"] or ZERO
    return {"pcs": pcs, "gw": gw, "nw": nw, "value": value}


def customer_rows(date_from, date_to, party=None):
    qs = (
        BillLine.objects.select_related("bill", "bill__party", "product")
        .prefetch_related("packing_items__packaging_type")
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
            current = {
                "party": r["party"],
                "doc_no": r["doc_no"],
                "date": r["date"],
                "voucher": r["voucher"],
                "voucher_kind": r["voucher_kind"],
                "url_name": r["url_name"],
                "rows": [],
            }
            groups.append(current)
            key = k
        current["rows"].append(r)
    for g in groups:
        g["totals"] = totals_of(g["rows"])
    return groups
