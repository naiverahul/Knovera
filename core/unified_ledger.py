"""Customer unified ledger: account, detail, booking, and packing in one grid.

Account debit, credit, and balance come from Party.ledger_rows, so the
closing figure matches Customer Ledger. GST is the bill's own tax, already
inside that debit — it is not added again.

Item view keeps every account row (balance stays continuous) and keeps
only that item's lines, lots, draws, and packing.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import DateField, F
from django.db.models.functions import Coalesce, TruncDate

from . import booking_fifo, detail_reports, returnable
from .models import (
    Bill,
    BillLine,
    Booking,
    BookingMaterial,
    PackingTransaction,
    PartyVoucher,
    PartyVoucherBillAdjust,
    Product,
    Purchase,
)
from .party_balance import has_docs_through

ZERO = Decimal("0")
M2 = Decimal("0.01")
Q3 = Decimal("0.001")

_SPECS = (
    ("date", "Date", "Transaction", False),
    ("type", "Transaction", "Transaction", False),
    ("doc", "Bill / Voucher", "Transaction", False),
    ("item", "Item", "Transaction", False),
    ("source", "Source ledger", "Transaction", False),
    ("pack", "Packing material", "Transaction", False),
    ("nos", "NOS", "Quantity and weight", True),
    ("gw", "GW (kg)", "Quantity and weight", True),
    ("nw", "NW (kg)", "Quantity and weight", True),
    ("pack_nos", "Pack out NOS", "Quantity and weight", True),
    ("pack_kg", "Pack out (kg)", "Quantity and weight", True),
    ("pack_in_nos", "Pack in NOS", "Quantity and weight", True),
    ("pack_in_kg", "Pack in (kg)", "Quantity and weight", True),
    ("held_nos", "Held NOS", "Quantity and weight", True),
    ("held_kg", "Held (kg)", "Quantity and weight", True),
    ("booked", "Booked (kg)", "Quantity and weight", True),
    ("drawn", "Drawn (kg)", "Quantity and weight", True),
    ("left", "Lot left (kg)", "Quantity and weight", True),
    ("rod_rate", "Rod rate", "Rate (₹/kg)", True),
    ("draw_rate", "Drawing", "Rate (₹/kg)", True),
    ("bunch_rate", "Bunching", "Rate (₹/kg)", True),
    ("total_rate", "Total rate", "Rate (₹/kg)", True),
    ("book_rate", "Booking rate", "Rate (₹/kg)", True),
    ("gst_rate", "GST %", "Rate (₹/kg)", True),
    ("line_amt", "Line amount", "Amount (₹)", True),
    ("draw_amt", "Drawing amt", "Amount (₹)", True),
    ("freight", "Other charges", "Amount (₹)", True),
    ("taxable", "Taxable value", "Amount (₹)", True),
    ("gst", "GST", "Amount (₹)", True),
    ("bill_total", "Bill total", "Amount (₹)", True),
    ("debit", "Debit", "Amount (₹)", True),
    ("credit", "Credit", "Amount (₹)", True),
    ("balance", "Balance", "Amount (₹)", True),
)
_ITEM_SPEC = ("alloc", "Item share", "Amount (₹)", True)


def _specs(item_view):
    return _SPECS + ((_ITEM_SPEC,) if item_view else ())


def _money(v):
    if v is None or v == "":
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(M2)


def _qty(v):
    if v is None or v == "":
        return None
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(Q3)


def _fmt_m(v, *, blank_zero=True):
    if v is None:
        return ""
    v = _money(v)
    if blank_zero and v == 0:
        return ""
    return f"{v:.2f}"


def _fmt_q(v, *, blank_zero=True):
    if v is None:
        return ""
    v = _qty(v)
    if v is None:
        return ""
    if blank_zero and v == 0:
        return ""
    return f"{v:.3f}"


def _fmt_d(d):
    return d.strftime("%d/%m/%Y") if d else ""


def _fmt_bal(v):
    if v is None:
        return ""
    v = _money(v)
    side = "Dr" if v >= 0 else "Cr"
    return f"{v:.2f} {side}"


def _cells(display, specs):
    return [{"v": display.get(key, ""), "n": num} for key, _label, _band, num in specs]


class _Avg:
    def __init__(self):
        self.w = ZERO
        self.s = ZERO

    def add(self, weight, rate):
        if not weight or rate is None:
            return
        self.w += weight
        self.s += rate * weight

    def value(self):
        if not self.w:
            return None
        return (self.s / self.w).quantize(M2)


class _Totals:
    _SUM = (
        "nos", "gw", "nw", "pack_nos", "pack_kg", "pack_in_nos", "pack_in_kg",
        "line_amt", "draw_amt", "bunch_amt", "freight", "debit", "credit", "alloc",
    )

    def __init__(self):
        self.sum = defaultdict(lambda: ZERO)
        self.rod = _Avg()
        self.draw = _Avg()
        self.bunch = _Avg()
        self.total = _Avg()
        self.book = _Avg()
        self.gst = _Avg()

    def add(self, kind, raw):
        if kind == "booking":
            self.sum["booked"] += raw.get("booked") or ZERO
            self.sum["left"] += raw.get("left") or ZERO
        if kind == "bookdraw":
            drawn = raw.get("drawn") or ZERO
            self.sum["drawn"] += drawn
            self.book.add(drawn, raw.get("book_rate"))
        sign = raw.get("sign") or Decimal("1")
        for key in self._SUM:
            val = raw.get(key)
            if val:
                self.sum[key] += val
        if kind == "bill":
            for key in ("taxable", "gst", "bill_total"):
                val = raw.get(key)
                if val:
                    self.sum[key] += sign * val
            if raw.get("taxable") and raw.get("gst_rate") is not None:
                self.gst.add(raw["taxable"], raw["gst_rate"])
        if kind == "line":
            w = abs(raw.get("nw") or ZERO)
            if w:
                self.rod.add(w, raw.get("rod_rate"))
                self.draw.add(w, raw.get("draw_rate"))
                self.bunch.add(w, raw.get("bunch_rate"))
                self.total.add(w, raw.get("total_rate"))

    def display(self, closing):
        s = self.sum
        return {
            "type": "Total",
            "nos": _fmt_q(s["nos"]),
            "gw": _fmt_q(s["gw"]),
            "nw": _fmt_q(s["nw"]),
            "pack_nos": _fmt_q(s["pack_nos"]),
            "pack_kg": _fmt_q(s["pack_kg"]),
            "pack_in_nos": _fmt_q(s["pack_in_nos"]),
            "pack_in_kg": _fmt_q(s["pack_in_kg"]),
            "booked": _fmt_q(s["booked"]),
            "drawn": _fmt_q(s["drawn"]),
            "left": _fmt_q(s["left"], blank_zero=False) if s["booked"] else "",
            "rod_rate": _fmt_m(self.rod.value()),
            "draw_rate": _fmt_m(self.draw.value()),
            "bunch_rate": _fmt_m(self.bunch.value()),
            "total_rate": _fmt_m(self.total.value()),
            "book_rate": _fmt_m(self.book.value()),
            "gst_rate": _fmt_m(self.gst.value()),
            "line_amt": _fmt_m(s["line_amt"], blank_zero=False),
            "draw_amt": _fmt_m(s["draw_amt"]),
            "bunch_amt": _fmt_m(s["bunch_amt"]),
            "freight": _fmt_m(s["freight"]),
            "taxable": _fmt_m(s["taxable"], blank_zero=False),
            "gst": _fmt_m(s["gst"]),
            "bill_total": _fmt_m(s["bill_total"], blank_zero=False),
            "debit": _fmt_m(s["debit"], blank_zero=False),
            "credit": _fmt_m(s["credit"], blank_zero=False),
            "balance": _fmt_bal(closing),
            "alloc": _fmt_m(s["alloc"]),
        }

    def summary(self, closing):
        s = self.sum
        return {
            "closing": _fmt_bal(closing),
            "debit": _fmt_m(s["debit"], blank_zero=False),
            "credit": _fmt_m(s["credit"], blank_zero=False),
            "nw": _fmt_q(s["nw"]),
            "line_amt": _fmt_m(s["line_amt"], blank_zero=False),
        }


def _period_products(party, date_from, date_to):
    line_ids = BillLine.objects.filter(
        bill__party=party,
        bill__bill_date__gte=date_from,
        bill__bill_date__lte=date_to,
        product__isnull=False,
    ).values_list("product_id", flat=True)
    book_ids = BookingMaterial.objects.filter(
        booking__party=party,
        booking__booking_date__gte=date_from,
        booking__booking_date__lte=date_to,
    ).exclude(
        booking__status__in=(Booking.Status.DRAFT, Booking.Status.CANCELLED),
    ).values_list("product_id", flat=True)
    ids = set(line_ids) | set(book_ids)
    if not ids:
        return []
    return list(Product.objects.filter(pk__in=ids).order_by("name"))


def _gst(bill):
    taxable = _money(bill.taxable)
    gst = _money(bill.tax_amount)
    if not gst:
        gst = _money((bill.cgst or ZERO) + (bill.sgst or ZERO) + (bill.igst or ZERO))
    if not taxable:
        return None, gst
    rate = (gst / taxable * Decimal("100")).quantize(M2)
    return rate, gst


def _sign(bill):
    return Decimal("-1") if bill.is_credit else Decimal("1")


def _line_display(bill, line, detail, basis):
    sign = _sign(bill)
    nw = _qty(detail["nw"])
    gw = _qty(detail["gw"])
    nos = _qty(detail["pcs"])
    rod = detail["rod_rate"] or ZERO
    draw = detail["drawing_rate"] or ZERO
    bunch = detail["bunching_rate"] or ZERO
    total = detail["total_rate"] or ZERO
    line_amt = _money(detail["value"]) * sign
    draw_amt = _money(detail["drawing_value"]) * sign
    bunch_amt = _money(detail["bunching_value"]) * sign
    show_nos = None if nos is None else nos * sign
    show_gw = None if gw is None else gw * sign
    show_nw = None if nw is None else nw * sign
    display = {
        "date": _fmt_d(bill.bill_date),
        "type": "Bill line",
        "doc": bill.bill_no,
        "item": detail["size"] or "—",
        "source": "Detail ledger",
        "pack": detail["packing_material"] or "",
        "basis": basis,
        "nos": _fmt_q(show_nos),
        "gw": _fmt_q(show_gw),
        "nw": _fmt_q(show_nw),
        "rod_rate": _fmt_m(rod),
        "draw_rate": _fmt_m(draw),
        "bunch_rate": _fmt_m(bunch),
        "total_rate": _fmt_m(total),
        "line_amt": _fmt_m(line_amt),
        "draw_amt": _fmt_m(draw_amt),
        "bunch_amt": _fmt_m(bunch_amt),
    }
    raw = {
        "sign": sign,
        "nos": (nos or ZERO) * sign,
        "gw": (gw or ZERO) * sign,
        "nw": (nw or ZERO) * sign,
        "rod_rate": rod,
        "draw_rate": draw,
        "bunch_rate": bunch,
        "total_rate": total,
        "line_amt": line_amt,
        "draw_amt": draw_amt,
        "bunch_amt": bunch_amt,
    }
    return display, raw


def _bill_header(bill, acct, basis):
    rate, gst = _gst(bill)
    debit = acct["debit"] or None
    credit = acct["credit"] or None
    if debit == 0:
        debit = None
    if credit == 0:
        credit = None
    display = {
        "date": _fmt_d(bill.bill_date),
        "type": bill.get_doc_type_display(),
        "doc": bill.bill_no,
        "item": "—",
        "source": "Account ledger",
        "basis": basis,
        "gst_rate": _fmt_m(rate, blank_zero=False) if rate is not None else "",
        "taxable": _fmt_m(bill.taxable, blank_zero=False),
        "gst": _fmt_m(gst),
        "bill_total": _fmt_m(bill.grand_total, blank_zero=False),
        "debit": _fmt_m(debit),
        "credit": _fmt_m(credit),
        "balance": _fmt_bal(acct["balance"]),
    }
    raw = {
        "sign": _sign(bill),
        "gst_rate": rate,
        "taxable": _money(bill.taxable),
        "gst": gst,
        "bill_total": _money(bill.grand_total),
        "debit": _money(debit) if debit else ZERO,
        "credit": _money(credit) if credit else ZERO,
    }
    return display, raw


def _charge_row(bill, amount, label, basis):
    text = label or "Other charges"
    display = {
        "date": _fmt_d(bill.bill_date),
        "type": text,
        "doc": bill.bill_no,
        "item": "—",
        "source": "Detail ledger",
        "basis": basis,
        "freight": _fmt_m(amount),
    }
    return display, {"freight": _money(amount) * _sign(bill)}


def _account_row(acct, *, type_label, css):
    obj = acct["obj"]
    doc = getattr(obj, "voucher_no", None) or getattr(obj, "purchase_no", None) or ""
    if isinstance(obj, Purchase):
        doc = obj.supplier_bill_no or obj.purchase_no
    debit = acct["debit"] or None
    credit = acct["credit"] or None
    display = {
        "date": _fmt_d(acct["date"]),
        "type": type_label,
        "doc": doc,
        "item": "—",
        "source": "Account ledger",
        "basis": "source",
        "debit": _fmt_m(debit),
        "credit": _fmt_m(credit),
        "balance": _fmt_bal(acct["balance"]),
    }
    raw = {
        "debit": _money(debit) if debit else ZERO,
        "credit": _money(credit) if credit else ZERO,
    }
    return css, display, raw


def _packing_date(tx):
    when = returnable.ledger_when(tx)
    if when is None:
        return None
    return when.date() if hasattr(when, "date") else when


def _load_packing(party, date_from, date_to):
    qs = (
        PackingTransaction.objects.filter(party=party)
        .exclude(transaction_type__in=(
            PackingTransaction.TransactionType.OPENING,
            PackingTransaction.TransactionType.PURCHASE,
        ))
        .select_related("packing_material", "dispatch", "empty_return", "bill")
        .annotate(doc_date=Coalesce(
            F("bill__bill_date"),
            F("empty_return__return_date"),
            TruncDate("dispatch__created_at"),
            TruncDate("created_at"),
            output_field=DateField(),
        ))
        .filter(doc_date__gte=date_from, doc_date__lte=date_to)
        .order_by("doc_date", "id")
    )
    cancel = returnable.cancelled_packing_q()
    return list(qs.exclude(cancel))


def _detail_opening(party, date_from, item_id):
    """NOS, NW, and line amount on bills dated before the report."""
    qs = (
        BillLine.objects.filter(bill__party=party, bill__bill_date__lt=date_from)
        .select_related("bill", "bill__party", "product")
        .prefetch_related(
            "packing_items__packaging_type",
            "bill__charges__charge_account",
            "bill__lines",
        )
        .order_by("bill__bill_date", "id")
    )
    if item_id is not None:
        qs = qs.filter(product_id=item_id)
    nos = nw = amt = ZERO
    hit = False
    for line in qs:
        detail = detail_reports._line_row(
            doc_no=line.bill.bill_no,
            date=line.bill.bill_date,
            party=line.bill.party,
            line=line,
            voucher=line.bill,
            voucher_kind="bill",
            url_name="bill-edit",
        )
        sign = _sign(line.bill)
        hit = True
        if detail["pcs"] is not None:
            nos += (_qty(detail["pcs"]) or ZERO) * sign
        if detail["nw"] is not None:
            nw += (_qty(detail["nw"]) or ZERO) * sign
        amt += _money(detail["value"]) * sign
    if not hit or (nos == 0 and nw == 0 and amt == 0):
        return None
    return {"nos": nos, "nw": nw, "line_amt": amt}


def _packing_held(party, date_from):
    """Reels still with the customer on the day before the report, per material."""
    buckets = defaultdict(lambda: {"nos": ZERO, "kg": ZERO, "name": ""})
    prior = (
        PackingTransaction.objects.filter(party=party)
        .exclude(transaction_type__in=(
            PackingTransaction.TransactionType.OPENING,
            PackingTransaction.TransactionType.PURCHASE,
        ))
        .select_related("packing_material")
        .annotate(doc_date=Coalesce(
            F("bill__bill_date"),
            F("empty_return__return_date"),
            TruncDate("dispatch__created_at"),
            TruncDate("created_at"),
            output_field=DateField(),
        ))
        .filter(doc_date__lt=date_from)
        .exclude(returnable.cancelled_packing_q())
    )
    for tx in prior:
        slot = buckets[tx.packing_material_id]
        slot["name"] = tx.packing_material.name
        slot["nos"] += tx.quantity or ZERO
        slot["kg"] += tx.actual_weight_kg or ZERO

    prior_bills = Bill.objects.filter(party=party, bill_date__lt=date_from)
    covered = set(
        PackingTransaction.objects.filter(bill__in=prior_bills).values_list("bill_id", flat=True)
    )
    lines = (
        BillLine.objects.filter(bill__in=prior_bills)
        .exclude(bill_id__in=covered)
        .prefetch_related("packing_items__packaging_type")
    )
    for line in lines:
        for pi in line.packing_items.all():
            if not pi.qty and not pi.actual_weight_kg:
                continue
            slot = buckets[pi.packaging_type_id]
            slot["name"] = pi.packaging_type.name
            slot["nos"] += -(pi.qty or ZERO)
            slot["kg"] += -(pi.actual_weight_kg or ZERO)

    held = []
    for slot in buckets.values():
        nos = -(slot["nos"])
        kg = -(slot["kg"])
        if nos == 0 and kg == 0:
            continue
        held.append((slot["name"], nos, kg))
    held.sort()
    return held


def _open_display(date_from, source, **fields):
    display = {
        "date": _fmt_d(date_from),
        "type": "Opening balance",
        "doc": "Opening balance",
        "source": source,
        "basis": "source",
    }
    display.update(fields)
    return display


def _dispatch_bills(txs):
    ids = [t.dispatch_id for t in txs if t.dispatch_id and not t.bill_id]
    if not ids:
        return {}
    return dict(Bill.objects.filter(dispatch_id__in=ids).values_list("dispatch_id", "pk"))


def build(party, date_from, date_to, *, item_id=None):
    """Flat rows for one customer and period. item_id turns on item view."""
    item_view = item_id is not None
    specs = _specs(item_view)
    account = party.ledger_rows(date_from=date_from, date_to=date_to)
    opening = party.balance_as_of(date_from - timedelta(days=1))
    show_opening = opening != 0 or has_docs_through(party.pk, date_from - timedelta(days=1))

    bill_ids = [r["obj"].pk for r in account if isinstance(r["obj"], Bill)]
    slip_by_bill = {}
    if bill_ids:
        slip_by_bill = {
            pk: slip or ""
            for pk, slip in Bill.objects.filter(pk__in=bill_ids).values_list("pk", "dispatch__slip_no")
        }
    lines_by_bill = defaultdict(list)
    detail_by_bill = defaultdict(list)
    if bill_ids:
        line_qs = (
            BillLine.objects.filter(bill_id__in=bill_ids)
            .select_related("bill", "bill__party", "product")
            .prefetch_related(
                "packing_items__packaging_type",
                "bill__charges__charge_account",
                "bill__lines",
            )
            .order_by("bill_id", "sort_order", "id")
        )
        for line in line_qs:
            detail = detail_reports._line_row(
                doc_no=line.bill.bill_no,
                date=line.bill.bill_date,
                party=line.bill.party,
                line=line,
                voucher=line.bill,
                voucher_kind="bill",
                url_name="bill-edit",
            )
            lines_by_bill[line.bill_id].append(line)
            detail_by_bill[line.bill_id].append(detail)

    value_by_bill = {
        bid: sum((d["value"] or ZERO for d in details), ZERO)
        for bid, details in detail_by_bill.items()
    }
    item_value_by_bill = defaultdict(lambda: ZERO)
    if item_view:
        for bid, lines in lines_by_bill.items():
            for line, detail in zip(lines, detail_by_bill[bid]):
                if line.product_id == item_id:
                    item_value_by_bill[bid] += detail["value"] or ZERO

    groups = booking_fifo.walk(
        party_id=party.pk,
        product_id=item_id if item_view else None,
        date_from=date_from,
        date_to=date_to,
    )
    draws_by_bill = defaultdict(list)
    lot_entries = []
    booking_open = []
    for group in groups:
        product = group["product"]
        opening_lot = group.get("opening") or None
        if opening_lot and opening_lot.get("remaining"):
            booking_open.append((product, opening_lot))
        for stmt in group["statements"]:
            if date_from <= stmt["date"] <= date_to:
                lot_entries.append((stmt, product))
            for draw in stmt["draws"]:
                draws_by_bill[draw["bill_id"]].append((stmt, product, draw))

    txs = [] if item_view else _load_packing(party, date_from, date_to)
    bill_by_dispatch = _dispatch_bills(txs)
    account_bills = set(bill_ids)
    packed = defaultdict(lambda: {
        "nos": ZERO, "kg": ZERO, "date": None, "name": "", "doc": "", "bill_id": None,
    })
    standalone = []
    for tx in txs:
        bid = tx.bill_id or bill_by_dispatch.get(tx.dispatch_id)
        if bid not in account_bills:
            bid = None
        qty = tx.quantity or ZERO
        wt = tx.actual_weight_kg or ZERO
        if qty == 0 and wt == 0:
            continue
        if bid:
            slot = packed[(bid, tx.packing_material_id)]
            slot["nos"] += qty
            slot["kg"] += wt
            slot["name"] = tx.packing_material.name
            slot["bill_id"] = bid
            slot["date"] = tx.doc_date
        else:
            standalone.append(tx)

    # Bills with packing on the line but no factory movement yet.
    for bid, lines in lines_by_bill.items():
        if any(key[0] == bid for key in packed):
            continue
        if item_view:
            continue
        for line in lines:
            for pi in line.packing_items.all():
                if not pi.qty:
                    continue
                slot = packed[(bid, pi.packaging_type_id)]
                slot["nos"] += -(pi.qty or ZERO)
                slot["kg"] += -(pi.actual_weight_kg or ZERO)
                slot["name"] = pi.packaging_type.name
                slot["bill_id"] = bid
                slot["date"] = line.bill.bill_date

    voucher_ids = [r["obj"].pk for r in account if isinstance(r["obj"], PartyVoucher)]
    adjusts_by = defaultdict(list)
    if item_view and voucher_ids:
        for adj in PartyVoucherBillAdjust.objects.filter(
            voucher_id__in=voucher_ids, bill_id__isnull=False,
        ):
            adjusts_by[adj.voucher_id].append(adj)

    totals = _Totals()
    entries = []

    def push(date, rank, tie, css, kind, display, raw, extras=None):
        totals.add(kind, raw)
        entries.append((date, rank, tie, css, _cells(display, specs), _sheet(display, extras)))

    for acct in account:
        obj = acct["obj"]
        if isinstance(obj, Bill):
            basis = "bill-level" if item_view else "source"
            display, raw = _bill_header(obj, acct, basis)
            push(obj.bill_date, 1, obj.pk, "k-bill", "bill", display, raw, [
                ("Dispatch", slip_by_bill.get(obj.pk, "")),
            ])
            show = []
            for line, detail in zip(lines_by_bill[obj.pk], detail_by_bill[obj.pk]):
                if item_view and line.product_id != item_id:
                    continue
                show.append((line, detail))
            has_item = bool(show) if item_view else True
            for line, detail in show:
                display, raw = _line_display(obj, line, detail, "source")
                push(obj.bill_date, 1, obj.pk, "k-line", "line", display, raw)
                if item_view:
                    for pi in line.packing_items.all():
                        if not pi.qty:
                            continue
                        display = {
                            "date": _fmt_d(obj.bill_date),
                            "type": "Packing issue",
                            "doc": obj.bill_no,
                            "item": detail["size"] or "—",
                            "source": "Packing ledger",
                            "pack": pi.packaging_type.name,
                            "basis": "source",
                            "pack_nos": _fmt_q(pi.qty),
                            "pack_kg": _fmt_q(pi.actual_weight_kg),
                        }
                        raw = {
                            "pack_nos": _qty(pi.qty) or ZERO,
                            "pack_kg": _qty(pi.actual_weight_kg) or ZERO,
                        }
                        push(obj.bill_date, 1, obj.pk, "k-packing", "packing", display, raw)
            if has_item or not item_view:
                if detail_by_bill[obj.pk]:
                    freight = detail_by_bill[obj.pk][0]["other_charges"]
                    label = detail_by_bill[obj.pk][0]["charges_label"]
                else:
                    charges = detail_reports.charge_rows(obj)
                    freight = detail_reports.other_charges_of(obj, charges)
                    label = detail_reports.charges_label(charges)
                if freight:
                    display, raw = _charge_row(
                        obj, freight, label, "bill-level" if item_view else "source",
                    )
                    push(obj.bill_date, 1, obj.pk, "k-charge", "charge", display, raw)
            for stmt, product, draw in draws_by_bill.get(obj.pk, ()):
                display = {
                    "date": _fmt_d(draw["date"]),
                    "type": "Booking draw",
                    "doc": obj.bill_no,
                    "item": product.name,
                    "source": "Booking ledger",
                    "lot": stmt["doc"],
                    "basis": "source",
                    "drawn": _fmt_q(draw["qty"]),
                    "book_rate": _fmt_m(stmt["rate"]),
                }
                raw = {"drawn": _qty(draw["qty"]) or ZERO, "book_rate": stmt["rate"]}
                push(obj.bill_date, 1, obj.pk, "k-draw", "bookdraw", display, raw, [
                    ("Lot", stmt["doc"]),
                    ("Lot date", _fmt_d(stmt["date"])),
                    ("Lot quantity (kg)", _fmt_q(stmt["qty"])),
                    ("Lot rate ₹/kg", _fmt_m(stmt["rate"])),
                    ("Drawn on this bill (kg)", _fmt_q(draw["qty"])),
                    ("Left on the lot (kg)", _fmt_q(stmt["remaining"], blank_zero=False)),
                    ("Product", product.name),
                ])
            for (bid, _mid), slot in packed.items():
                if bid != obj.pk or (slot["nos"] == 0 and slot["kg"] == 0):
                    continue
                out = slot["nos"] < 0 or slot["kg"] < 0
                nos = abs(slot["nos"])
                kg = abs(slot["kg"])
                display = {
                    "date": _fmt_d(slot["date"] or obj.bill_date),
                    "type": "Packing issue" if out else "Packing return",
                    "doc": obj.bill_no,
                    "item": "—",
                    "source": "Packing ledger",
                    "pack": slot["name"],
                    "basis": "source",
                }
                raw = {}
                if out:
                    display["pack_nos"] = _fmt_q(nos)
                    display["pack_kg"] = _fmt_q(kg)
                    raw = {"pack_nos": nos, "pack_kg": kg}
                    css = "k-packing"
                    kind = "packing"
                else:
                    display["pack_in_nos"] = _fmt_q(nos)
                    display["pack_in_kg"] = _fmt_q(kg)
                    raw = {"pack_in_nos": nos, "pack_in_kg": kg}
                    css = "k-return"
                    kind = "packreturn"
                push(obj.bill_date, 1, obj.pk, css, kind, display, raw)
            continue

        if isinstance(obj, PartyVoucher):
            kind_css = "k-receipt" if obj.voucher_type == PartyVoucher.Type.RECEIPT else "k-adjust"
            label = "Receipt" if obj.voucher_type == PartyVoucher.Type.RECEIPT else "Payment"
            css, display, raw = _account_row(acct, type_label=label, css=kind_css)
            if item_view:
                alloc = _item_alloc(adjusts_by.get(obj.pk, ()), item_value_by_bill, value_by_bill)
                if alloc is not None:
                    display["alloc"] = _fmt_m(alloc)
                    raw["alloc"] = alloc
                    display["basis"] = "bill-level"
            push(acct["date"], 2, obj.pk, css, "receipt", display, raw, [
                ("Reference", getattr(obj, "reference", "") or ""),
                ("Against", getattr(obj, "against", "") or ""),
            ])
            continue

        css, display, raw = _account_row(acct, type_label="Purchase", css="k-adjust")
        push(acct["date"], 1, getattr(obj, "pk", 0), css, "bill", display, raw)

    for stmt, product in lot_entries:
        display = {
            "date": _fmt_d(stmt["date"]),
            "type": "Booking done",
            "doc": stmt["doc"],
            "item": product.name,
            "source": "Booking ledger",
            "lot": stmt["doc"],
            "basis": "lot-level" if item_view else "source",
            "booked": _fmt_q(stmt["qty"]),
            "left": _fmt_q(stmt["remaining"], blank_zero=False),
            "book_rate": _fmt_m(stmt["rate"]),
        }
        raw = {
            "booked": _qty(stmt["qty"]) or ZERO,
            "left": _qty(stmt["remaining"]) or ZERO,
            "book_rate": stmt["rate"],
        }
        push(stmt["date"], 0, stmt["booking_id"], "k-booking", "booking", display, raw, [
            ("Booking voucher", stmt["doc"]),
            ("Booked on", _fmt_d(stmt["date"])),
            ("Quantity booked (kg)", _fmt_q(stmt["qty"])),
            ("Rate booked ₹/kg", _fmt_m(stmt["rate"])),
            ("Still left (kg)", _fmt_q(stmt["remaining"], blank_zero=False)),
            ("Product", product.name),
        ])

    for tx in standalone:
        day = tx.doc_date or _packing_date(tx)
        if day is None or day < date_from or day > date_to:
            continue
        out = (tx.quantity or ZERO) < 0 or (tx.actual_weight_kg or ZERO) < 0
        nos = abs(tx.quantity or ZERO)
        kg = abs(tx.actual_weight_kg or ZERO)
        doc = ""
        if tx.bill_id and tx.bill:
            doc = tx.bill.bill_no
        elif tx.empty_return_id and tx.empty_return:
            doc = tx.empty_return.slip_no
        elif tx.dispatch_id and tx.dispatch:
            doc = tx.dispatch.slip_no
        display = {
            "date": _fmt_d(day),
            "type": "Packing issue" if out else "Packing return",
            "doc": doc or "—",
            "item": "—",
            "source": "Packing ledger",
            "pack": tx.packing_material.name,
            "basis": "source",
        }
        if out:
            display["pack_nos"] = _fmt_q(nos)
            display["pack_kg"] = _fmt_q(kg)
            raw = {"pack_nos": _qty(nos) or ZERO, "pack_kg": _qty(kg) or ZERO}
            css, kind = "k-packing", "packing"
        else:
            display["pack_in_nos"] = _fmt_q(nos)
            display["pack_in_kg"] = _fmt_q(kg)
            raw = {"pack_in_nos": _qty(nos) or ZERO, "pack_in_kg": _qty(kg) or ZERO}
            css, kind = "k-return", "packreturn"
        push(day, 3, tx.pk, css, kind, display, raw)

    entries.sort(key=lambda e: (e[0], e[1], e[2]))
    rows = []

    def open_row(display):
        rows.append({
            "css": "k-open",
            "cells": _cells(display, specs),
            "sheet": _sheet(display),
        })

    if show_opening:
        open_row({
            "date": _fmt_d(date_from),
            "type": "Opening balance",
            "source": "Account ledger",
            "basis": "source",
            "balance": _fmt_bal(opening),
        })
    detail_open = _detail_opening(party, date_from, item_id)
    if detail_open:
        open_row(_open_display(
            date_from, "Detail ledger",
            nos=_fmt_q(detail_open["nos"]),
            nw=_fmt_q(detail_open["nw"]),
            line_amt=_fmt_m(detail_open["line_amt"], blank_zero=False),
        ))
    for product, lot in sorted(booking_open, key=lambda pair: pair[0].name.lower()):
        open_row(_open_display(
            date_from, "Booking ledger",
            doc=f"Opening · {product.name}",
            item=product.name,
            left=_fmt_q(lot["remaining"], blank_zero=False),
            book_rate=_fmt_m(lot.get("average_rate")),
        ))
    if not item_view:
        for name, nos, kg in _packing_held(party, date_from):
            open_row(_open_display(
                date_from, "Packing ledger",
                pack=name,
                held_nos=_fmt_q(nos),
                held_kg=_fmt_q(kg),
            ))
    for _date, _rank, _tie, css, cells, sheet in entries:
        rows.append({"css": css, "cells": cells, "sheet": sheet})

    closing = account[-1]["balance"] if account else opening
    summary = totals.summary(closing)
    total_cells = _cells(totals.display(closing), specs)
    return {
        "rows": rows,
        "total_cells": total_cells,
        "columns": [{"key": k, "label": label, "num": num} for k, label, _b, num in specs],
        "bands": _bands(specs),
        "summary": summary,
        "products": _period_products(party, date_from, date_to),
        "item_view": item_view,
        "show_opening": show_opening,
    }


_BASIS = {
    "source": "Printed in the source ledger.",
    "bill-level": "A source figure for the whole bill, not one item.",
    "lot-level": "The lot is the booking. This item drew part of it.",
}
_SKIP_SHEET = {"date", "type", "doc", "source", "basis"}


def _sheet(display, extras=None):
    pairs = []
    seen = set()
    for label, val in extras or []:
        text = "" if val is None else str(val).strip()
        if not text:
            continue
        pairs.append([label, text])
        seen.add(text)
    specs = _SPECS + ((_ITEM_SPEC,) if display.get("alloc") else ())
    for key, label, _band, _num in specs:
        if key in _SKIP_SHEET:
            continue
        text = (display.get(key) or "").strip()
        if not text or text in seen:
            continue
        pairs.append([label, text])
        seen.add(text)
    basis = display.get("basis") or "source"
    return json.dumps({
        "title": display.get("type") or "Transaction",
        "sub": " · ".join(p for p in (
            display.get("date"), display.get("source"), display.get("doc"),
        ) if p),
        "basis": basis,
        "note": _BASIS.get(basis, _BASIS["source"]),
        "pairs": pairs,
    })


def _bands(specs):
    bands = []
    for _key, _label, band, _num in specs:
        if bands and bands[-1]["label"] == band:
            bands[-1]["span"] += 1
        else:
            bands.append({"label": band, "span": 1})
    return bands


def _item_alloc(adjusts, item_value_by_bill, value_by_bill):
    alloc = ZERO
    hit = False
    for adj in adjusts:
        item_val = item_value_by_bill.get(adj.bill_id) or ZERO
        if not item_val:
            continue
        total = value_by_bill.get(adj.bill_id) or ZERO
        if not total:
            continue
        hit = True
        alloc += _money(adj.adjust_amt * item_val / total)
    return alloc if hit else None
