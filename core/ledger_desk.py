"""Voucher preview for the supplier and customer ledger desk.

Reads the objects already attached to ledger rows. Empty fields stay out.
Cash receipts and payments do not carry GST.
"""

from decimal import Decimal

from django.db.models import prefetch_related_objects
from django.urls import reverse

from core.inr import indian_group
from core.models import Bill, PartyVoucher, Purchase


def decorate(rows, party=None):
    bills, purchases, vouchers = [], [], []
    for row in rows:
        obj = row.get("obj")
        if isinstance(obj, Bill):
            bills.append(obj)
        elif isinstance(obj, Purchase):
            purchases.append(obj)
        elif isinstance(obj, PartyVoucher):
            vouchers.append(obj)
    if bills:
        prefetch_related_objects(bills, "lines__product__unit", "created_by")
    if purchases:
        prefetch_related_objects(
            purchases,
            "lines__product__unit",
            "lines__packing_material",
            "purchase_account",
            "created_by",
        )
    if vouchers:
        prefetch_related_objects(
            vouchers,
            "lines__party",
            "lines__ledger_account",
            "bill_adjusts",
            "created_by",
            "party",
        )
    party_name = party.name if party is not None else ""
    summaries = []
    for row in rows:
        summary = summarize(row, party_name)
        row["summary"] = summary
        summaries.append(summary)
    return summaries


def summarize(row, party_name=""):
    obj = row.get("obj")
    amount = row.get("debit") or row.get("credit") or Decimal("0")
    side = "Dr" if row.get("debit") else "Cr"
    if isinstance(obj, Bill):
        return _bill(obj, amount, side, party_name)
    if isinstance(obj, Purchase):
        return _purchase(obj, amount, side, party_name)
    if isinstance(obj, PartyVoucher):
        return _voucher(obj, amount, side)
    return None


def _bill(bill, amount, side, party_name):
    rates = {line.gst_percent for line in bill.lines.all()}
    gst = _pct(next(iter(rates))) if len(rates) == 1 else ""
    items = []
    for line in bill.lines.all():
        unit = (line.unit_label or _unit(line.product)).strip()
        meta = _qty_rate(line.units, line.rate, unit)
        line_amt = line.taxable_amount or (line.units * line.net_rate)
        items.append({
            "name": line.product.name if line.product_id and line.product else (line.description or ""),
            "meta": meta,
            "amount": _rupee(line_amt),
        })
    return {
        "type": (bill.voucher_title or "Sales Invoice").upper(),
        "number": bill.bill_no,
        "amount": _rupee(amount),
        "side": side,
        "fields": _fields([
            ("Date", _dmy(bill.bill_date)),
            ("Customer", party_name),
            ("Ledger", bill.sales_account or "Sales"),
            ("GST", gst),
            ("Tax", _rupee(bill.tax_amount)),
            ("Narration", bill.notes),
            ("Created", _created(bill.created_at, bill.bill_date, bill.created_by)),
        ]),
        "lines": [],
        "items": [it for it in items if it["name"] or it["amount"]],
        "bills": [],
        "open_url": reverse("bill-edit", args=[bill.pk]),
    }


def _purchase(purchase, amount, side, party_name):
    items = []
    for line in purchase.lines.all():
        if line.product_id and line.product:
            name = line.product.name
            unit = _unit(line.product)
        elif line.packing_material_id and line.packing_material:
            name = line.packing_material.name
            unit = ""
        else:
            name = line.description
            unit = ""
        items.append({
            "name": name,
            "meta": _qty_rate(line.qty, line.rate, unit),
            "amount": _rupee(line.amount),
        })
    return {
        "type": (purchase.voucher_title or "Purchase Invoice").upper(),
        "number": purchase.purchase_no,
        "amount": _rupee(amount),
        "side": side,
        "fields": _fields([
            ("Date", _dmy(purchase.purchase_date)),
            ("Supplier", party_name),
            ("Supplier invoice #", purchase.supplier_bill_no),
            ("Ledger", purchase.ledger_account_label),
            ("GST", _pct(purchase.gst_percent)),
            ("Tax", _rupee(purchase.tax_amount)),
            ("Narration", purchase.notes or purchase.detail_notes),
            ("Created", _created(purchase.created_at, purchase.purchase_date, purchase.created_by)),
        ]),
        "lines": [],
        "items": [it for it in items if it["name"] or it["amount"]],
        "bills": [],
        "open_url": reverse("purchase-edit", args=[purchase.pk]),
    }


def _voucher(voucher, amount, side):
    lines = []
    for line in voucher.lines.all():
        note = (line.narration or "").strip()
        lines.append({
            "name": line.account_label,
            "amount": _rupee(line.amount),
            "note": note,
        })
    bills = []
    for adj in voucher.bill_adjusts.all():
        if not adj.bill_amt or not adj.adjust_amt:
            continue
        bills.append({
            "bill": adj.bill_no,
            "amount": _rupee(adj.bill_amt),
            "due": _rupee(adj.due_amt),
            "adj": _rupee(adj.adjust_amt),
        })
    narration = (voucher.note or "").strip()
    if not narration:
        narration = next((ln["note"] for ln in lines if ln["note"]), "")
    account = ""
    if lines:
        account = lines[0]["name"]
    elif voucher.party_id:
        account = voucher.party.name
    kind = "RECEIPT" if voucher.voucher_type == PartyVoucher.Type.RECEIPT else "PAYMENT"
    return {
        "type": kind,
        "number": voucher.voucher_no,
        "amount": _rupee(amount),
        "side": side,
        "fields": _fields([
            ("Date", _dmy(voucher.voucher_date)),
            ("Account", account),
            ("Ledger", "CASHAC"),
            ("Mode", voucher.get_mode_display()),
            ("Deposit", voucher.get_deposit_display()),
            ("Against", voucher.against),
            ("Narration", narration),
            ("Created", _created(voucher.created_at, voucher.voucher_date, voucher.created_by)),
        ]),
        "lines": lines,
        "items": [],
        "bills": bills,
        "open_url": reverse("voucher-edit", args=[voucher.voucher_type, voucher.pk]),
    }


def _fields(pairs):
    out = []
    for label, value in pairs:
        text = (value or "").strip() if isinstance(value, str) else value
        if text:
            out.append([label, text])
    return out


def _created(created_at, doc_date, user):
    when = created_at.date() if created_at else doc_date
    label = _dmy(when)
    if user is not None and getattr(user, "pk", None):
        name = user.get_username()
        if name:
            return f"{label} · {name}"
    return label


def _dmy(day):
    if not day:
        return ""
    return day.strftime("%d/%m/%Y")


def _pct(value):
    if value is None or value == "":
        return ""
    num = Decimal(value)
    if num == num.to_integral():
        return f"{int(num)}%"
    return f"{indian_group(num, 2)}%"


def _rupee(value):
    if value is None or value == "":
        return ""
    return "₹" + indian_group(value, 2)


def _unit(product):
    unit = getattr(product, "unit", None) if product is not None else None
    if unit is None:
        return ""
    return getattr(unit, "code", "") or ""


def _qty_rate(qty, rate, unit):
    if qty is None:
        return ""
    qty_s = indian_group(qty, 3)
    bits = qty_s
    if unit:
        bits = f"{qty_s} {unit}"
    if rate is None:
        return bits
    return f"{bits} · ₹{indian_group(rate, 2)}"
