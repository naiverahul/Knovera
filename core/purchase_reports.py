"""INTAC Purchase Analysis reports. Views parse GET and render."""

from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth, TruncQuarter

from .models import Party, Product, ProductCategory, Purchase, PurchaseLine
from . import stock_reports, supplier_reports

ZERO = Decimal("0")
DEC0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=2))
QTY0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=3))
DETAIL_CAP = 2000
PAIR_CAP = 1200
SUMMARY_CAP = 800


def _capped(qs, limit):
    items = list(qs[: limit + 1])
    truncated = len(items) > limit
    if truncated:
        items = items[:limit]
    return items, truncated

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
        return {
            "rows": rows, "totals": totals, "group": "monthly",
            "labels": BOOK_LABELS, "return_class": RETURN_CLASS, "truncated": False,
        }

    rows = []
    totals = _blank_totals()
    purchases, truncated = _capped(qs.prefetch_related("lines"), DETAIL_CAP)
    for pur in purchases:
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
        if not truncated:
            _add_money(totals, amount, tax, others, bill_amount, qty)
            _add_money(totals[_bucket_key(pur.doc_type)], amount, tax, others, bill_amount, qty)
    if truncated:
        totals = _kind_totals(qs, others_expr)
    else:
        totals["has_split"] = False
        totals = _mark_split(totals)
    return {
        "rows": rows, "totals": totals, "group": "daily",
        "labels": BOOK_LABELS, "return_class": RETURN_CLASS,
        "truncated": truncated, "cap": DETAIL_CAP,
    }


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
        qs = qs.filter(
            Q(product__goods_type=goods_type)
            | Q(product__goods_type="", product__category__goods_type=goods_type)
        )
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
    lines, truncated = _capped(
        qs.order_by("purchase__purchase_date", "purchase_id", "id"), DETAIL_CAP,
    )
    for ln in lines:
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
    qty = qs.aggregate(q=Coalesce(Sum("qty"), QTY0))["q"] or ZERO
    pur_agg = Purchase.objects.filter(pk__in=qs.values("purchase_id")).aggregate(
        bill_amount=Coalesce(Sum("grand_total"), DEC0),
        tax=Coalesce(Sum("tax_amount"), DEC0),
    )
    return {
        "rows": rows,
        "totals": {
            "bill_amount": pur_agg["bill_amount"] or ZERO,
            "tax": pur_agg["tax"] or ZERO,
            "qty": qty,
        },
        "truncated": truncated, "cap": DETAIL_CAP,
    }


def product_wise(
    date_from, date_to, *, party=None, salesman="", product=None,
    category_id=None, goods_type="", summary=True, bucket="",
):
    qs = _line_qs(
        date_from, date_to, party=party, salesman=salesman, product=product,
        category_id=category_id, goods_type=goods_type,
    )
    if not summary:
        items, truncated = _capped(
            qs.order_by("purchase__purchase_date", "id"), DETAIL_CAP,
        )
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
            for ln in items
        ]
        agg = qs.aggregate(
            units=Coalesce(Sum("qty"), DEC0),
            amount=Coalesce(Sum(line_amount_expr()), DEC0),
        )
        return {
            "rows": rows,
            "totals": {"units": agg["units"] or ZERO, "amount": agg["amount"] or ZERO},
            "mode": "detail", "truncated": truncated, "cap": DETAIL_CAP,
        }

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
    items, truncated = _capped(grouped, SUMMARY_CAP)
    rows = []
    for r in items:
        rows.append({
            "period": r.get("period") if trunc else None,
            "product": r["product__name"] or r["description"] or "—",
            "code": r["product__code"] or "",
            "units": r["units"] or ZERO,
            "amount": r["amount"] or ZERO,
        })
    agg = qs.aggregate(
        units=Coalesce(Sum("qty"), DEC0),
        amount=Coalesce(Sum(line_amount_expr()), DEC0),
    )
    return {
        "rows": rows,
        "totals": {"units": agg["units"] or ZERO, "amount": agg["amount"] or ZERO},
        "mode": "summary", "bucket": bucket, "truncated": truncated, "cap": SUMMARY_CAP,
    }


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
    if min_amount:
        grouped = grouped.filter(amount__gt=min_amount)
    items, truncated = _capped(grouped, SUMMARY_CAP)
    rows = []
    for r in items:
        rows.append({
            "period": r.get("period"),
            "party": r["party__name"],
            "city": r["party__city"] or "",
            "amount": r["amount"] or ZERO,
            "n": r["n"],
        })
    if truncated:
        agg = qs.aggregate(amount=Coalesce(Sum(signed), DEC0), n=Count("id"))
        totals = {"amount": agg["amount"] or ZERO, "n": agg["n"] or 0}
    else:
        totals = {
            "amount": sum((r["amount"] or ZERO) for r in rows),
            "n": sum(r["n"] for r in rows),
        }
    return {
        "rows": rows, "totals": totals, "bucket": bucket,
        "truncated": truncated, "cap": SUMMARY_CAP,
    }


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
        items, truncated = _capped(grouped, PAIR_CAP)
        cap = PAIR_CAP
        rows = [
            {
                "party": r["purchase__party__name"],
                "product": r["product__name"] or r["description"] or "—",
                "units": r["units"] or ZERO,
                "amount": r["amount"] or ZERO,
            }
            for r in items
        ]
    else:
        order = ("purchase__party__name", "product__name", "purchase__purchase_date") if layout == "party_item" else (
            "product__name", "purchase__party__name", "purchase__purchase_date",
        )
        items, truncated = _capped(qs.order_by(*order), DETAIL_CAP)
        cap = DETAIL_CAP
        rows = [
            {
                "date": ln.purchase.purchase_date,
                "bill_no": bill_no(ln.purchase),
                "party": ln.purchase.party.name,
                "product": ln.product.name if ln.product_id else ln.description,
                "units": ln.qty,
                "amount": money(ln.amount),
            }
            for ln in items
        ]
    agg = qs.aggregate(
        units=Coalesce(Sum("qty"), DEC0),
        amount=Coalesce(Sum(line_amount_expr()), DEC0),
    )
    return {
        "rows": rows,
        "totals": {"units": agg["units"] or ZERO, "amount": agg["amount"] or ZERO},
        "truncated": truncated, "cap": cap,
    }


def states_cities():
    return supplier_reports.party_places()
