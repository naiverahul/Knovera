"""INTAC Sales Analysis reports. Views parse GET and render."""

from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth, TruncQuarter

from .expense_models import CommissionEntry, PaymentStatus, SalesPerson
from .models import Bill, BillLine, Party, Product, ProductCategory
from . import stock_reports

ZERO = Decimal("0")
DEC0 = Value(ZERO, output_field=DecimalField(max_digits=14, decimal_places=2))

SALES_DOC_TYPES = (Bill.DocType.INVOICE, Bill.DocType.SERVICE)
CREDIT_DOC_TYPES = Bill.CREDIT_TYPES
DEBIT_DOC_TYPES = (Bill.DocType.DEBIT_NOTE,)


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
    elif doc_types:
        qs = qs.filter(doc_type__in=doc_types)
    if party is not None:
        qs = qs.filter(party=party)
    qs = apply_salesperson(qs, sp)
    q = (q or "").strip()
    if q:
        qs = qs.filter(Q(bill_no__icontains=q) | Q(party__name__icontains=q))
    return qs


def book(date_from, date_to, *, doc_types=None, party=None, sp=None, q="", note="sales", group="daily"):
    qs = _bills(
        date_from, date_to, doc_types=doc_types, party=party, sp=sp, q=q, note=note,
    )
    if group == "monthly":
        rows = list(
            qs.annotate(period=TruncMonth("bill_date"))
            .values("period")
            .annotate(
                amount=Coalesce(Sum("taxable"), DEC0),
                tax=Coalesce(Sum("tax_amount"), DEC0),
                others=Coalesce(Sum(_others_expr()), DEC0),
                bill_amount=Coalesce(Sum("grand_total"), DEC0),
                n=Count("id"),
            )
            .order_by("period")
        )
        totals = {
            "amount": sum((r["amount"] or ZERO) for r in rows),
            "tax": sum((r["tax"] or ZERO) for r in rows),
            "others": sum((r["others"] or ZERO) for r in rows),
            "bill_amount": sum((r["bill_amount"] or ZERO) for r in rows),
        }
        return {"rows": rows, "totals": totals, "group": "monthly"}

    rows = []
    totals = {"amount": ZERO, "tax": ZERO, "others": ZERO, "bill_amount": ZERO}
    for bill in qs[:2000]:
        others = money(bill.other_charges_bt + bill.other_charges_at + bill.round_off)
        row = {
            "bill": bill,
            "date": bill.bill_date,
            "bill_no": bill.bill_no,
            "party": bill.party.name,
            "amount": money(bill.taxable),
            "tax": money(bill.tax_amount),
            "others": others,
            "bill_amount": money(bill.grand_total),
            "salesman": bill.salesman,
        }
        rows.append(row)
        totals["amount"] += row["amount"]
        totals["tax"] += row["tax"]
        totals["others"] += row["others"]
        totals["bill_amount"] += row["bill_amount"]
    return {"rows": rows, "totals": totals, "group": "daily"}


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
