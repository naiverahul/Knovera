"""INTAC A/P (Supplier Report) calculations. Views parse GET and render.

Mirrors ``ar_reports``: purchase invoices instead of sales bills, payments
instead of receipts, debit notes instead of credit notes.
"""

from collections import defaultdict
from datetime import timedelta

from django.db.models import Max, Sum

from .ar_reports import ZERO, money, opening_settled
from .models import Party, PartyVoucher, PartyVoucherBillAdjust, PartyVoucherLine, Purchase

SUPPLIER_TYPES = (Party.Type.SUPPLIER, Party.Type.BOTH)


def suppliers_qs():
    return Party.objects.filter(
        is_active=True, party_type__in=SUPPLIER_TYPES,
    ).order_by("name", "id")


def due_on(purchase, party):
    if purchase.due_date:
        return purchase.due_date
    return purchase.purchase_date + timedelta(days=party.credit_days or 0)


def invoice_no(purchase):
    return (purchase.supplier_bill_no or "").strip() or purchase.purchase_no


def salesman_choices():
    return list(
        Purchase.objects.exclude(salesman="")
        .values_list("salesman", flat=True)
        .distinct()
        .order_by("salesman")
    )


def party_places():
    qs = suppliers_qs()
    states = list(
        qs.exclude(state="").values_list("state", flat=True).distinct().order_by("state")
    )
    cities = list(
        qs.exclude(city="").values_list("city", flat=True).distinct().order_by("city")
    )
    return states, cities


def _paid_maps():
    adj = {
        pid: money(s)
        for pid, s in (
            PartyVoucherBillAdjust.objects.filter(purchase_id__isnull=False)
            .values("purchase_id")
            .annotate(s=Sum("adjust_amt"))
            .values_list("purchase_id", "s")
        )
    }
    for bill_no, s in (
        PartyVoucherBillAdjust.objects.filter(
            purchase__isnull=True, bill__isnull=True,
        )
        .exclude(bill_no="")
        .values("bill_no")
        .annotate(s=Sum("adjust_amt"))
        .values_list("bill_no", "s")
    ):
        adj.setdefault(f"no:{bill_no}", money(s))
    credited = {
        pid: money(s)
        for pid, s in (
            Purchase.objects.filter(
                doc_type__in=Purchase.DEBIT_TYPES, against_purchase_id__isnull=False,
            )
            .values("against_purchase_id")
            .annotate(s=Sum("grand_total"))
            .values_list("against_purchase_id", "s")
        )
    }
    last_pay = dict(
        PartyVoucherBillAdjust.objects.filter(purchase_id__isnull=False)
        .values("purchase_id")
        .annotate(d=Max("voucher__voucher_date"))
        .values_list("purchase_id", "d")
    )
    return adj, credited, last_pay


def payments_by_party():
    """Payment amounts posted to each supplier (lines, else header-only)."""
    lined = {
        row["party_id"]: money(row["s"])
        for row in (
            PartyVoucherLine.objects.filter(
                party_id__isnull=False,
                voucher__voucher_type=PartyVoucher.Type.PAYMENT,
            )
            .values("party_id")
            .annotate(s=Sum("amount"))
        )
    }
    lined_voucher_ids = set(
        PartyVoucherLine.objects.values_list("voucher_id", flat=True)
    )
    header_qs = PartyVoucher.objects.filter(
        voucher_type=PartyVoucher.Type.PAYMENT, party_id__isnull=False,
    )
    if lined_voucher_ids:
        header_qs = header_qs.exclude(id__in=lined_voucher_ids)
    out = dict(lined)
    for row in header_qs.values("party_id").annotate(s=Sum("amount")):
        pid = row["party_id"]
        out[pid] = money(out.get(pid, ZERO) + money(row["s"]))
    return out


def allocated_by_party():
    out = {
        row["purchase__party_id"]: money(row["s"])
        for row in (
            PartyVoucherBillAdjust.objects.filter(purchase_id__isnull=False)
            .values("purchase__party_id")
            .annotate(s=Sum("adjust_amt"))
        )
        if row["purchase__party_id"]
    }
    for pid, s in opening_settled(PartyVoucher.Type.PAYMENT).items():
        out[pid] = money(out.get(pid, ZERO) + s)
    return out


def unadjusted_map():
    paid = payments_by_party()
    for row in (
        Purchase.objects.filter(doc_type__in=Purchase.DEBIT_TYPES, against_purchase__isnull=True)
        .values("party_id").annotate(s=Sum("grand_total"))
    ):
        paid[row["party_id"]] = money(paid.get(row["party_id"], ZERO) + money(row["s"]))
    alloc = allocated_by_party()
    pids = set(paid) | set(alloc)
    out = {}
    for pid in pids:
        leftover = money(paid.get(pid, ZERO) - alloc.get(pid, ZERO))
        if leftover > 0:
            out[pid] = leftover
    return out


def load_invoice_rows(
    *,
    as_of,
    party=None,
    only_due=False,
    min_days=0,
    salesman="",
    state="",
    city="",
    auto_adjust=False,
):
    """Open (and optionally overdue) supplier invoices as of a date."""
    qs = (
        Purchase.objects.filter(
            is_cash=False,
            purchase_date__lte=as_of,
            party__is_active=True,
            party__party_type__in=SUPPLIER_TYPES,
        )
        .exclude(doc_type__in=Purchase.NON_PAYABLE_TYPES)
        .select_related("party")
        .order_by("party__name", "purchase_date", "id")
    )
    if party is not None:
        qs = qs.filter(party=party)
    if salesman:
        qs = qs.filter(salesman=salesman)
    if state:
        qs = qs.filter(party__state=state)
    if city:
        qs = qs.filter(party__city=city)

    adj, credited, last_pay = _paid_maps()
    rows = []
    for pur in qs:
        cash = adj.get(pur.pk, ZERO)
        if cash == 0:
            cash = adj.get(f"no:{pur.purchase_no}", ZERO)
        received = money(cash + credited.get(pur.pk, ZERO))
        balance = money(pur.grand_total - received)
        due = due_on(pur, pur.party)
        rows.append({
            "bill": None,
            "purchase": pur,
            "party": pur.party,
            "bill_no": invoice_no(pur),
            "bill_date": pur.purchase_date,
            "amount": money(pur.grand_total),
            "received": received,
            "balance": balance,
            "days": (as_of - pur.purchase_date).days,
            "not_due": as_of < due,
            "trndate": last_pay.get(pur.pk) or pur.purchase_date,
            "salesman": pur.salesman,
        })

    if auto_adjust:
        leftover = unadjusted_map()
        by_party = defaultdict(list)
        for r in rows:
            by_party[r["party"].pk].append(r)
        for pid, items in by_party.items():
            left = leftover.get(pid, ZERO)
            if left <= 0:
                continue
            items.sort(key=lambda r: (r["bill_date"], r["purchase"].pk))
            for r in items:
                if left <= 0:
                    break
                take = min(r["balance"], left)
                if take <= 0:
                    continue
                r["received"] = money(r["received"] + take)
                r["balance"] = money(r["balance"] - take)
                left = money(left - take)

    out = []
    for r in rows:
        if r["balance"] <= 0:
            continue
        if only_due and r["not_due"]:
            continue
        if min_days and r["days"] < min_days:
            continue
        out.append(r)
    return out
