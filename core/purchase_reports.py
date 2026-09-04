"""INTAC Purchase Analysis reports. Views parse GET and render."""

from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth, TruncQuarter

from .models import Party, Product, ProductCategory, Purchase, PurchaseLine
from . import stock_reports, supplier_reports

ZERO = Decimal("0")
DEC0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=2))
QTY0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=3))

PURCHASE_DOC_TYPES = (Purchase.DocType.INVOICE, Purchase.DocType.SERVICE)
DEBIT_DOC_TYPES = Purchase.DEBIT_TYPES
JOURNAL_DOC_TYPES = (Purchase.DocType.JOURNAL_CREDIT,)
NON_BOOK_TYPES = Purchase.DEBIT_TYPES + (Purchase.DocType.JOURNAL_CREDIT, Purchase.DocType.CHALLAN)
NOTE_LABELS = {
    Purchase.DocType.DEBIT_NOTE: "Debit Note",
    Purchase.DocType.DEBIT_NO_INV: "Debit Note",
}
BOOK_LABELS = {
    "book": "Purchase",
    "return": "Debit Note (Returned)",
    "debit": "Debit Note",
}
RETURN_CLASS = "is-debit"


def parse_period(request):
    return stock_reports.parse_period(request, fy=True, default_days=365)


def money(v) -> Decimal:
    if v is None:
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(Decimal("0.01"))


def suppliers():
    return supplier_reports.suppliers_qs()


def salesman_choices():
    return supplier_reports.salesman_choices()


def party_from_request(request, key="party"):
    raw = (request.GET.get(key) or request.POST.get(key) or "").strip()
    if raw.isdigit():
        return Party.objects.filter(pk=raw).first()
    return None


def product_from_request(request):
    raw = (request.GET.get("product") or "").strip()
    if raw.isdigit():
        return Product.objects.filter(pk=raw).first()
    return None


def bill_no(purchase):
    return supplier_reports.invoice_no(purchase)


def apply_salesman(qs, salesman, *, line=False):
    if not salesman:
        return qs
    key = "purchase__salesman__iexact" if line else "salesman__iexact"
    return qs.filter(**{key: salesman})


def _others_expr():
    return F("other_charges_bt") + F("other_charges_at") + F("round_off_amount")


def line_amount_expr():
    disc = Coalesce(F("discount_percent"), Value(ZERO, output_field=DecimalField(max_digits=6, decimal_places=2)))
    return ExpressionWrapper(
        F("qty") * F("rate") * (Value(Decimal("100")) - disc) / Value(Decimal("100")),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )


def _purchases(date_from, date_to, *, doc_types=None, party=None, salesman="", q="", note="purchase"):
    qs = (
        Purchase.objects.filter(purchase_date__range=(date_from, date_to))
        .select_related("party")
        .order_by("purchase_date", "id")
    )
    if note == "purchase":
        qs = qs.exclude(doc_type__in=NON_BOOK_TYPES)
        if doc_types:
            qs = qs.filter(doc_type__in=doc_types)
    elif note == "debit":
        qs = qs.filter(doc_type__in=DEBIT_DOC_TYPES)
    elif note == "journal":
        qs = qs.filter(doc_type__in=JOURNAL_DOC_TYPES)
    elif note == "all":
        qs = qs.exclude(doc_type=Purchase.DocType.CHALLAN)
    elif doc_types:
        qs = qs.filter(doc_type__in=doc_types)
    if party is not None:
        qs = qs.filter(party=party)
    qs = apply_salesman(qs, salesman)
    q = (q or "").strip()
    if q:
        qs = qs.filter(
            Q(purchase_no__icontains=q)
            | Q(supplier_bill_no__icontains=q)
            | Q(party__name__icontains=q)
        )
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
    if doc_type in DEBIT_DOC_TYPES:
        return "return"
    return "book"


def _line_qty(obj):
    return sum((ln.qty or ZERO for ln in obj.lines.all()), ZERO)


def _qty_by(qs, group):
    return {
        r[group]: r["qty"] or ZERO
        for r in qs.order_by().values(group).annotate(qty=Coalesce(Sum("lines__qty"), QTY0))
    }


def _kind_totals(qs, others_expr):
    money_by = {
        r["doc_type"]: r
        for r in qs.order_by().values("doc_type").annotate(
            amount=Coalesce(Sum("taxable"), DEC0),
            tax=Coalesce(Sum("tax_amount"), DEC0),
            others=Coalesce(Sum(others_expr), DEC0),
            bill_amount=Coalesce(Sum("grand_total"), DEC0),
        )
    }
    qty_by = _qty_by(qs, "doc_type")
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


def book(date_from, date_to, *, doc_types=None, party=None, salesman="", q="", note="purchase", group="daily"):
    qs = _purchases(
        date_from, date_to, doc_types=doc_types, party=party, salesman=salesman, q=q, note=note,
    )
    others_expr = _others_expr()
    if group == "monthly":
        rows = list(
            qs.annotate(period=TruncMonth("purchase_date"))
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
        qty_by = _qty_by(qs.annotate(period=TruncMonth("purchase_date")), "period")
        for r in rows:
            r["qty"] = qty_by.get(r["period"], ZERO)
        totals = _kind_totals(qs, others_expr)
        return {"rows": rows, "totals": totals, "group": "monthly", "labels": BOOK_LABELS, "return_class": RETURN_CLASS}

    rows = []
    totals = _blank_totals()
    for pur in qs.prefetch_related("lines")[:2000]:
        others = money(pur.other_charges_bt + pur.other_charges_at + pur.round_off_amount)
        qty = _line_qty(pur)
        amount, tax, bill_amount = money(pur.taxable), money(pur.tax_amount), money(pur.grand_total)
        is_debit = pur.doc_type in DEBIT_DOC_TYPES
        row = {
            "purchase": pur,
            "date": pur.purchase_date,
            "bill_no": bill_no(pur),
            "party": pur.party.name,
            "qty": qty,
            "amount": amount,
            "tax": tax,
            "others": others,
            "bill_amount": bill_amount,
            "salesman": pur.salesman,
            "doc_type": pur.doc_type,
            "is_debit": is_debit,
            "is_credit": False,
            "is_return": is_debit,
            "note_label": NOTE_LABELS.get(pur.doc_type, ""),
            "row_class": "is-debit" if is_debit else "",
        }
        rows.append(row)
        _add_money(totals, amount, tax, others, bill_amount, qty)
        _add_money(totals[_bucket_key(pur.doc_type)], amount, tax, others, bill_amount, qty)
    totals["has_split"] = False
    return {"rows": rows, "totals": _mark_split(totals), "group": "daily", "labels": BOOK_LABELS, "return_class": RETURN_CLASS}


def _line_qs(
    date_from, date_to, *, party=None, salesman="", product=None, category_id=None, goods_type="",
):
    qs = (
        PurchaseLine.objects.filter(purchase__purchase_date__range=(date_from, date_to))
        .exclude(purchase__doc_type__in=NON_BOOK_TYPES)
        .select_related("purchase", "purchase__party", "product", "product__category")
    )
    if party is not None:
        qs = qs.filter(purchase__party=party)
    qs = apply_salesman(qs, salesman, line=True)
    if product is not None:
        qs = qs.filter(product=product)
    if category_id:
        qs = qs.filter(product__category_id=category_id)
    if goods_type in ProductCategory.GoodsType.values:
        qs = qs.filter(product__category__goods_type=goods_type)
    return qs


def register(date_from, date_to, *, party=None, salesman="", q="", product=None):
    qs = _line_qs(date_from, date_to, party=party, salesman=salesman, product=product)
    q = (q or "").strip()
    if q:
        qs = qs.filter(
            Q(purchase__purchase_no__icontains=q)
            | Q(purchase__supplier_bill_no__icontains=q)
            | Q(purchase__party__name__icontains=q)
            | Q(product__name__icontains=q)
            | Q(description__icontains=q)
        )
    rows = []
    seen = set()
    totals = {"bill_amount": ZERO, "tax": ZERO, "qty": ZERO}
    for ln in qs.order_by("purchase__purchase_date", "purchase_id", "id")[:2000]:
        pur = ln.purchase
        disc = ln.discount_percent or ZERO
        rate = money(ln.rate * (Decimal("100") - disc) / Decimal("100"))
        row = {
            "purchase": pur,
            "date": pur.purchase_date,
            "bill_no": bill_no(pur),
            "party": pur.party.name,
            "product": ln.product.name if ln.product_id else (ln.description or "—"),
            "qty": ln.qty,
            "rate": rate,
            "bill_amount": money(pur.grand_total),
            "tax": money(pur.tax_amount),
        }
        rows.append(row)
        totals["qty"] += ln.qty or ZERO
        if pur.pk not in seen:
            seen.add(pur.pk)
            totals["bill_amount"] += row["bill_amount"]
            totals["tax"] += row["tax"]
    return {"rows": rows, "totals": totals}


def product_wise(
    date_from, date_to, *, party=None, salesman="", product=None,
    category_id=None, goods_type="", summary=True, bucket="",
):
    qs = _line_qs(
        date_from, date_to, party=party, salesman=salesman, product=product,
        category_id=category_id, goods_type=goods_type,
    )
    if not summary:
        rows = [
            {
                "date": ln.purchase.purchase_date,
                "bill_no": bill_no(ln.purchase),
                "party": ln.purchase.party.name,
                "product": ln.product.name if ln.product_id else ln.description,
                "units": ln.qty,
                "amount": money(ln.amount),
                "purchase": ln.purchase,
            }
            for ln in qs.order_by("purchase__purchase_date", "id")[:2000]
        ]
        totals = {
            "units": sum((r["units"] or ZERO) for r in rows),
            "amount": sum((r["amount"] or ZERO) for r in rows),
        }
        return {"rows": rows, "totals": totals, "mode": "detail"}

    values = ["product_id", "description", "product__name", "product__code"]
    trunc = None
    if bucket == "monthly":
        qs = qs.annotate(period=TruncMonth("purchase__purchase_date"))
        values = ["period"] + values
        trunc = "period"
    elif bucket == "quarterly":
        qs = qs.annotate(period=TruncQuarter("purchase__purchase_date"))
        values = ["period"] + values
        trunc = "period"
    grouped = (
        qs.values(*values)
        .annotate(units=Coalesce(Sum("qty"), DEC0), amount=Coalesce(Sum(line_amount_expr()), DEC0))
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
    date_from, date_to, *, party=None, salesman="", state="", city="",
    min_amount=ZERO, bucket="",
):
    qs = _purchases(date_from, date_to, party=party, salesman=salesman, note="purchase")
    if state:
        qs = qs.filter(party__state=state)
    if city:
        qs = qs.filter(party__city=city)
    signed = Purchase.signed_expr("grand_total")
    values = ["party_id", "party__name", "party__city"]
    if bucket == "monthly":
        qs = qs.annotate(period=TruncMonth("purchase_date"))
        values = ["period"] + values
    elif bucket == "quarterly":
        qs = qs.annotate(period=TruncQuarter("purchase_date"))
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
    date_from, date_to, *, party=None, salesman="", product=None,
    layout="item_party", summary=True, goods_type="",
):
    qs = _line_qs(
        date_from, date_to, party=party, salesman=salesman, product=product,
        goods_type=goods_type,
    )
    if summary:
        grouped = (
            qs.values("purchase__party__name", "description", "product__name")
            .annotate(units=Coalesce(Sum("qty"), DEC0), amount=Coalesce(Sum(line_amount_expr()), DEC0))
        )
        if layout == "party_item":
            grouped = grouped.order_by("purchase__party__name", "product__name")
        else:
            grouped = grouped.order_by("product__name", "purchase__party__name")
        rows = [
            {
                "party": r["purchase__party__name"],
                "product": r["product__name"] or r["description"] or "—",
                "units": r["units"] or ZERO,
                "amount": r["amount"] or ZERO,
            }
            for r in grouped[:1200]
        ]
    else:
        order = ("purchase__party__name", "product__name", "purchase__purchase_date") if layout == "party_item" else (
            "product__name", "purchase__party__name", "purchase__purchase_date",
        )
        rows = [
            {
                "date": ln.purchase.purchase_date,
                "bill_no": bill_no(ln.purchase),
                "party": ln.purchase.party.name,
                "product": ln.product.name if ln.product_id else ln.description,
                "units": ln.qty,
                "amount": money(ln.amount),
            }
            for ln in qs.order_by(*order)[:2000]
        ]
    totals = {
        "units": sum((r["units"] or ZERO) for r in rows),
        "amount": sum((r["amount"] or ZERO) for r in rows),
    }
    return {"rows": rows, "totals": totals}


def states_cities():
    return supplier_reports.party_places()
