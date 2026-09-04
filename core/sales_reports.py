"""INTAC Sales Analysis reports. Views parse GET and render."""

from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth, TruncQuarter

from .expense_models import CommissionEntry, PaymentStatus, SalesPerson
from .models import Bill, BillLine, Party, Product, ProductCategory
from . import stock_reports

ZERO = Decimal("0")
DEC0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=2))
QTY0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=3))

SALES_DOC_TYPES = (Bill.DocType.INVOICE, Bill.DocType.SERVICE)
CREDIT_DOC_TYPES = Bill.CREDIT_TYPES
DEBIT_DOC_TYPES = (Bill.DocType.DEBIT_NOTE,)
NOTE_LABELS = {
    Bill.DocType.CREDIT_NOTE: "Credit Note",
    Bill.DocType.CREDIT_NO_INV: "Credit Note",
    Bill.DocType.DEBIT_NOTE: "Debit Note",
}
BOOK_LABELS = {
    "book": "Sales",
    "return": "Credit Note (Returned)",
    "debit": "Debit Note",
}
RETURN_CLASS = "is-credit"


def parse_period(request):
    return stock_reports.parse_period(request, fy=True, default_days=365)


def money(v) -> Decimal:
    if v is None:
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(Decimal("0.01"))


def customers():
    return Party.objects.filter(
        is_active=True,
        party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH],
    ).order_by("name")


def salespersons():
    return SalesPerson.objects.order_by("name")


def salesperson_lookup_payload(people):
    return [
        {
            "id": p.pk, "code": p.salesperson_no or "", "name": p.name,
            "area": p.area or "", "mobile": p.mobile or "",
            "ctype": p.commission_type, "rate": str(p.commission_rate or 0),
        }
        for p in people
    ]


def bill_lookup_payload(bills):
    return [
        {
            "id": b.pk, "code": b.bill_no or "", "name": b.party.name,
            "date": b.bill_date.isoformat() if b.bill_date else "",
            "amount": str(b.grand_total or 0),
        }
        for b in bills
    ]


def salesperson_from_request(request, key="salesperson"):
    raw = (request.POST.get(key) or request.GET.get(key) or "").strip()
    if raw.isdigit():
        return SalesPerson.objects.filter(pk=raw).first()
    return None


def party_from_request(request, key="party"):
    raw = (request.GET.get(key) or "").strip()
    if raw.isdigit():
        return Party.objects.filter(pk=raw).first()
    return None


def product_from_request(request):
    raw = (request.GET.get("product") or "").strip()
    if raw.isdigit():
        return Product.objects.filter(pk=raw).first()
    return None


def _bill_sp_q(sp, prefix=""):
    name = f"{prefix}salesman__iexact" if prefix else "salesman__iexact"
    comm = f"{prefix}commission_entries__salesperson" if prefix else "commission_entries__salesperson"
    return Q(**{name: sp.name}) | Q(**{comm: sp})


def apply_salesperson(qs, sp, *, line=False):
    if not sp:
        return qs
    return qs.filter(_bill_sp_q(sp, prefix="bill__" if line else "")).distinct()


def _others_expr():
    return F("other_charges_bt") + F("other_charges_at") + F("round_off")


def _bills(date_from, date_to, *, doc_types=None, party=None, sp=None, q="", note="sales"):
    qs = (
        Bill.objects.filter(bill_date__range=(date_from, date_to))
        .select_related("party")
        .order_by("bill_date", "id")
    )
    if note == "sales":
        qs = qs.exclude(doc_type__in=CREDIT_DOC_TYPES)
        if doc_types:
            qs = qs.filter(doc_type__in=doc_types)
    elif note == "credit":
        qs = qs.filter(doc_type__in=CREDIT_DOC_TYPES)
    elif note == "debit":
        qs = qs.filter(doc_type__in=DEBIT_DOC_TYPES)
    elif note == "all":
        pass
    elif doc_types:
        qs = qs.filter(doc_type__in=doc_types)
    if party is not None:
        qs = qs.filter(party=party)
    qs = apply_salesperson(qs, sp)
    q = (q or "").strip()
    if q:
        qs = qs.filter(Q(bill_no__icontains=q) | Q(party__name__icontains=q))
    return qs


def _money():
    return {"amount": ZERO, "tax": ZERO, "others": ZERO, "bill_amount": ZERO, "qty": ZERO}


def _blank_totals():
    t = _money()
    t["book"] = _money()
    t["return"] = _money()
    t["debit"] = _money()
    t["has_split"] = False
    return t


def _mark_split(totals):
    filled = sum(
        1 for key in ("book", "return", "debit")
        if totals[key]["qty"] or totals[key]["bill_amount"]
    )
    totals["has_split"] = filled > 1
    return totals


def _add_money(dst, amount, tax, others, bill_amount, qty):
    dst["amount"] += amount
    dst["tax"] += tax
    dst["others"] += others
    dst["bill_amount"] += bill_amount
    dst["qty"] += qty or ZERO


def _bucket_key(doc_type):
    if doc_type in CREDIT_DOC_TYPES:
        return "return"
    if doc_type in DEBIT_DOC_TYPES:
        return "debit"
    return "book"


def _line_qty(obj, field):
    return sum((getattr(ln, field) or ZERO for ln in obj.lines.all()), ZERO)


def _qty_by(qs, group, qty_field):
    return {
        r[group]: r["qty"] or ZERO
        for r in qs.order_by().values(group).annotate(
            qty=Coalesce(Sum(f"lines__{qty_field}"), QTY0),
        )
    }


def _kind_totals(qs, qty_field, others_expr):
    money_by = {
        r["doc_type"]: r
        for r in qs.order_by().values("doc_type").annotate(
            amount=Coalesce(Sum("taxable"), DEC0),
            tax=Coalesce(Sum("tax_amount"), DEC0),
            others=Coalesce(Sum(others_expr), DEC0),
            bill_amount=Coalesce(Sum("grand_total"), DEC0),
        )
    }
    qty_by = _qty_by(qs, "doc_type", qty_field)
    totals = _blank_totals()
    for doc_type, money in money_by.items():
        qty = qty_by.get(doc_type, ZERO)
        _add_money(
            totals, money["amount"], money["tax"], money["others"], money["bill_amount"], qty,
        )
        _add_money(
            totals[_bucket_key(doc_type)],
            money["amount"], money["tax"], money["others"], money["bill_amount"], qty,
        )
    totals["has_split"] = False
    return _mark_split(totals)


def book(date_from, date_to, *, doc_types=None, party=None, sp=None, q="", note="sales", group="daily"):
    qs = _bills(
        date_from, date_to, doc_types=doc_types, party=party, sp=sp, q=q, note=note,
    )
    others_expr = _others_expr()
    if group == "monthly":
        rows = list(
            qs.annotate(period=TruncMonth("bill_date"))
            .values("period")
            .annotate(
                amount=Coalesce(Sum("taxable"), DEC0),
                tax=Coalesce(Sum("tax_amount"), DEC0),
                others=Coalesce(Sum(others_expr), DEC0),
                bill_amount=Coalesce(Sum("grand_total"), DEC0),
                n=Count("id"),
            )
            .order_by("period")
        )
        qty_by = _qty_by(
            qs.annotate(period=TruncMonth("bill_date")), "period", "units",
        )
        for r in rows:
            r["qty"] = qty_by.get(r["period"], ZERO)
        totals = _kind_totals(qs, "units", others_expr)
        return {"rows": rows, "totals": totals, "group": "monthly", "labels": BOOK_LABELS, "return_class": RETURN_CLASS}

    rows = []
    totals = _blank_totals()
    for bill in qs.prefetch_related("lines")[:2000]:
        others = money(bill.other_charges_bt + bill.other_charges_at + bill.round_off)
        qty = _line_qty(bill, "units")
        amount, tax, bill_amount = money(bill.taxable), money(bill.tax_amount), money(bill.grand_total)
        is_credit = bill.doc_type in CREDIT_DOC_TYPES
        is_debit = bill.doc_type in DEBIT_DOC_TYPES
        row = {
            "bill": bill,
            "date": bill.bill_date,
            "bill_no": bill.bill_no,
            "party": bill.party.name,
            "qty": qty,
            "amount": amount,
            "tax": tax,
            "others": others,
            "bill_amount": bill_amount,
            "salesman": bill.salesman,
            "doc_type": bill.doc_type,
            "is_credit": is_credit,
            "is_debit": is_debit,
            "is_return": is_credit,
            "note_label": NOTE_LABELS.get(bill.doc_type, ""),
            "row_class": "is-credit" if is_credit else ("is-debit" if is_debit else ""),
        }
        rows.append(row)
        _add_money(totals, amount, tax, others, bill_amount, qty)
        _add_money(totals[_bucket_key(bill.doc_type)], amount, tax, others, bill_amount, qty)
    totals["has_split"] = False
    return {"rows": rows, "totals": _mark_split(totals), "group": "daily", "labels": BOOK_LABELS, "return_class": RETURN_CLASS}


def _line_qs(date_from, date_to, *, party=None, sp=None, product=None, category_id=None, goods_type=""):
    qs = (
        BillLine.objects.filter(
            bill__bill_date__range=(date_from, date_to),
        )
        .exclude(bill__doc_type__in=CREDIT_DOC_TYPES)
        .select_related("bill", "bill__party", "product", "product__category")
    )
    if party is not None:
        qs = qs.filter(bill__party=party)
    qs = apply_salesperson(qs, sp, line=True)
    if product is not None:
        qs = qs.filter(product=product)
    if category_id:
        qs = qs.filter(product__category_id=category_id)
    if goods_type in ProductCategory.GoodsType.values:
        qs = qs.filter(product__category__goods_type=goods_type)
    return qs


def product_wise(
    date_from, date_to, *, party=None, sp=None, product=None,
    category_id=None, goods_type="", summary=True, bucket="",
):
    qs = _line_qs(
        date_from, date_to, party=party, sp=sp, product=product,
        category_id=category_id, goods_type=goods_type,
    )
    if not summary:
        rows = [
            {
                "date": ln.bill.bill_date,
                "bill_no": ln.bill.bill_no,
                "party": ln.bill.party.name,
                "product": ln.product.name if ln.product_id else ln.description,
                "units": ln.units,
                "amount": money(ln.taxable_amount),
                "bill": ln.bill,
            }
            for ln in qs.order_by("bill__bill_date", "id")[:2000]
        ]
        totals = {
            "units": sum((r["units"] or ZERO) for r in rows),
            "amount": sum((r["amount"] or ZERO) for r in rows),
        }
        return {"rows": rows, "totals": totals, "mode": "detail"}

    values = ["product_id", "description", "product__name", "product__code"]
    trunc = None
    if bucket == "monthly":
        qs = qs.annotate(period=TruncMonth("bill__bill_date"))
        values = ["period"] + values
        trunc = "period"
    elif bucket == "quarterly":
        qs = qs.annotate(period=TruncQuarter("bill__bill_date"))
        values = ["period"] + values
        trunc = "period"
    grouped = (
        qs.values(*values)
        .annotate(units=Coalesce(Sum("units"), DEC0), amount=Coalesce(Sum("taxable_amount"), DEC0))
        .order_by("-amount")
    )
    rows = []
    for r in grouped[:800]:
        rows.append({
            "period": r.get("period") if trunc else None,
            "product": r["product__name"] or r["description"] or "—",
            "code": r["product__code"] or "",
            "units": r["units"] or ZERO,
            "amount": r["amount"] or ZERO,
        })
    totals = {
        "units": sum((r["units"] or ZERO) for r in rows),
        "amount": sum((r["amount"] or ZERO) for r in rows),
    }
    return {"rows": rows, "totals": totals, "mode": "summary", "bucket": bucket}


def party_wise(
    date_from, date_to, *, party=None, sp=None, state="", city="",
    min_amount=ZERO, summary=True, bucket="",
):
    qs = _bills(date_from, date_to, party=party, sp=sp, note="sales")
    if state:
        qs = qs.filter(party__state=state)
    if city:
        qs = qs.filter(party__city=city)
    signed = Bill.signed_total_expr()
    values = ["party_id", "party__name", "party__city"]
    if bucket == "monthly":
        qs = qs.annotate(period=TruncMonth("bill_date"))
        values = ["period"] + values
    elif bucket == "quarterly":
        qs = qs.annotate(period=TruncQuarter("bill_date"))
        values = ["period"] + values
    grouped = (
        qs.values(*values)
        .annotate(amount=Coalesce(Sum(signed), DEC0), n=Count("id"))
        .order_by("-amount")
    )
    rows = []
    for r in grouped:
        amt = r["amount"] or ZERO
        if min_amount and amt <= min_amount:
            continue
        rows.append({
            "period": r.get("period"),
            "party": r["party__name"],
            "city": r["party__city"] or "",
            "amount": amt,
            "n": r["n"],
        })
        if len(rows) >= 800:
            break
    totals = {"amount": sum((r["amount"] or ZERO) for r in rows), "n": sum(r["n"] for r in rows)}
    return {"rows": rows, "totals": totals, "bucket": bucket}


def party_product_wise(
    date_from, date_to, *, party=None, sp=None, product=None,
    layout="item_party", summary=True,
):
    qs = _line_qs(date_from, date_to, party=party, sp=sp, product=product)
    if summary:
        grouped = (
            qs.values("bill__party__name", "description", "product__name")
            .annotate(units=Coalesce(Sum("units"), DEC0), amount=Coalesce(Sum("taxable_amount"), DEC0))
        )
        if layout == "party_item":
            grouped = grouped.order_by("bill__party__name", "product__name")
        else:
            grouped = grouped.order_by("product__name", "bill__party__name")
        rows = [
            {
                "party": r["bill__party__name"],
                "product": r["product__name"] or r["description"] or "—",
                "units": r["units"] or ZERO,
                "amount": r["amount"] or ZERO,
            }
            for r in grouped[:1200]
        ]
    else:
        order = ("bill__party__name", "product__name", "bill__bill_date") if layout == "party_item" else (
            "product__name", "bill__party__name", "bill__bill_date",
        )
        rows = [
            {
                "date": ln.bill.bill_date,
                "bill_no": ln.bill.bill_no,
                "party": ln.bill.party.name,
                "product": ln.product.name if ln.product_id else ln.description,
                "units": ln.units,
                "amount": money(ln.taxable_amount),
            }
            for ln in qs.order_by(*order)[:2000]
        ]
    totals = {
        "units": sum((r["units"] or ZERO) for r in rows),
        "amount": sum((r["amount"] or ZERO) for r in rows),
    }
    return {"rows": rows, "totals": totals}


def states_cities(qs=None):
    qs = qs if qs is not None else customers()
    states = list(
        qs.exclude(state="").values_list("state", flat=True).distinct().order_by("state")
    )
    cities = list(
        qs.exclude(city="").values_list("city", flat=True).distinct().order_by("city")
    )
    return states, cities


def commission_entries(date_from, date_to, *, sp=None, party=None):
    qs = (
        CommissionEntry.objects.filter(sale_date__range=(date_from, date_to))
        .select_related("salesperson", "customer", "bill")
        .order_by("sale_date", "id")
    )
    if sp is not None:
        qs = qs.filter(salesperson=sp)
    if party is not None:
        qs = qs.filter(Q(customer=party) | Q(bill__party=party))
    return qs


def commission_summary(entries):
    by = {}
    for e in entries:
        row = by.setdefault(e.salesperson_id, {
            "salesperson": e.salesperson,
            "sale": ZERO, "commission": ZERO, "n": 0,
        })
        row["sale"] += e.sale_amount or ZERO
        row["commission"] += e.commission_amount or ZERO
        row["n"] += 1
    rows = sorted(by.values(), key=lambda r: r["salesperson"].name)
    totals = {
        "sale": sum((r["sale"] for r in rows), ZERO),
        "commission": sum((r["commission"] for r in rows), ZERO),
        "n": sum(r["n"] for r in rows),
    }
    return {"rows": rows, "totals": totals}


def unassigned_bills(date_from, date_to, sp, *, party=None, limit=200):
    """Sales bills in period with no live commission for this salesperson."""
    qs = _bills(date_from, date_to, party=party, note="sales")
    taken = CommissionEntry.objects.filter(
        salesperson=sp, bill_id__isnull=False,
    ).exclude(payment_status=PaymentStatus.CANCELLED).values_list("bill_id", flat=True)
    qs = qs.exclude(id__in=taken).exclude(bill_no="")
    return list(qs.select_related("party")[:limit])


def assignable_bills(date_from, date_to, *, party=None, limit=400):
    return list(
        _bills(date_from, date_to, party=party, note="sales")
        .select_related("party")[:limit]
    )
