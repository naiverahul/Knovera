"""INTAC A/R (Customer Report) calculations. Views parse GET and render."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Max, Sum

from .models import OPENING_ADJUST_NO, Bill, Party, PartyVoucher, PartyVoucherBillAdjust, PartyVoucherLine

ZERO = Decimal("0.00")
CUSTOMER_TYPES = (Party.Type.CUSTOMER, Party.Type.BOTH)


def money(v) -> Decimal:
    if v is None:
        return ZERO
    if not isinstance(v, Decimal):
        v = Decimal(str(v))
    return v.quantize(Decimal("0.01"))


def customers_qs():
    return Party.objects.filter(
        is_active=True, party_type__in=CUSTOMER_TYPES,
    ).order_by("name", "id")


def neighbors(party):
    ids = list(customers_qs().values_list("id", flat=True))
    try:
        i = ids.index(party.pk)
    except ValueError:
        return None, None
    prev_id = ids[i - 1] if i else None
    next_id = ids[i + 1] if i + 1 < len(ids) else None
    return prev_id, next_id


def due_on(bill, party):
    if bill.due_date:
        return bill.due_date
    return bill.bill_date + timedelta(days=party.credit_days or 0)


def aging_labels(buckets):
    labels = []
    prev = 0
    for edge in buckets:
        labels.append(f"{prev + 1} - {edge}" if prev else f"1 - {edge}")
        prev = edge
    labels.append("Or More")
    return labels


def bucket_index(days, buckets):
    days = max(0, int(days))
    for i, edge in enumerate(buckets):
        if days <= edge:
            return i
    return len(buckets)


def salesman_choices():
    return list(
        Bill.objects.exclude(salesman="")
        .values_list("salesman", flat=True)
        .distinct()
        .order_by("salesman")
    )


def party_places():
    qs = customers_qs()
    states = list(
        qs.exclude(state="").values_list("state", flat=True).distinct().order_by("state")
    )
    cities = list(
        qs.exclude(city="").values_list("city", flat=True).distinct().order_by("city")
    )
    return states, cities


def _received_maps():
    adj = {
        bid: money(s)
        for bid, s in (
            PartyVoucherBillAdjust.objects.filter(bill_id__isnull=False)
            .values("bill_id")
            .annotate(s=Sum("adjust_amt"))
            .values_list("bill_id", "s")
        )
    }
    credited = {
        bid: money(s)
        for bid, s in (
            Bill.objects.filter(
                doc_type__in=Bill.CREDIT_TYPES, against_bill_id__isnull=False,
            )
            .values("against_bill_id")
            .annotate(s=Sum("grand_total"))
            .values_list("against_bill_id", "s")
        )
    }
    last_pay = dict(
        PartyVoucherBillAdjust.objects.filter(bill_id__isnull=False)
        .values("bill_id")
        .annotate(d=Max("voucher__voucher_date"))
        .values_list("bill_id", "d")
    )
    return adj, credited, last_pay


def receipts_by_party():
    """Receipt amounts posted to each customer (lines, else header-only vouchers)."""
    lined = {
        row["party_id"]: money(row["s"])
        for row in (
            PartyVoucherLine.objects.filter(
                party_id__isnull=False,
                voucher__voucher_type=PartyVoucher.Type.RECEIPT,
            )
            .values("party_id")
            .annotate(s=Sum("amount"))
        )
    }
    lined_voucher_ids = set(
        PartyVoucherLine.objects.values_list("voucher_id", flat=True)
    )
    header_qs = PartyVoucher.objects.filter(
        voucher_type=PartyVoucher.Type.RECEIPT, party_id__isnull=False,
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
        row["bill__party_id"]: money(row["s"])
        for row in (
            PartyVoucherBillAdjust.objects.filter(bill_id__isnull=False)
            .values("bill__party_id")
            .annotate(s=Sum("adjust_amt"))
        )
        if row["bill__party_id"]
    }
    for pid, s in opening_settled(PartyVoucher.Type.RECEIPT).items():
        out[pid] = money(out.get(pid, ZERO) + s)
    return out


def opening_settled(voucher_type):
    """Money already set against each party's master opening balance."""
    return {
        row["voucher__party_id"]: money(row["s"])
        for row in (
            PartyVoucherBillAdjust.objects.filter(
                bill__isnull=True, purchase__isnull=True, bill_no=OPENING_ADJUST_NO,
                voucher__voucher_type=voucher_type,
            )
            .values("voucher__party_id")
            .annotate(s=Sum("adjust_amt"))
        )
        if row["voucher__party_id"]
    }


def unadjusted_map():
    rec = receipts_by_party()
    for row in (
        Bill.objects.filter(doc_type__in=Bill.CREDIT_TYPES, against_bill__isnull=True)
        .values("party_id").annotate(s=Sum("grand_total"))
    ):
        rec[row["party_id"]] = money(rec.get(row["party_id"], ZERO) + money(row["s"]))
    alloc = allocated_by_party()
    pids = set(rec) | set(alloc)
    out = {}
    for pid in pids:
        leftover = money(rec.get(pid, ZERO) - alloc.get(pid, ZERO))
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
    """Open (and optionally overdue) customer invoices as of a date."""
    qs = (
        Bill.objects.filter(
            is_cash=False,
            bill_date__lte=as_of,
            party__is_active=True,
            party__party_type__in=CUSTOMER_TYPES,
        )
        .exclude(doc_type__in=Bill.CREDIT_TYPES)
        .select_related("party")
        .order_by("party__name", "bill_date", "id")
    )
    if party is not None:
        qs = qs.filter(party=party)
    if salesman:
        qs = qs.filter(salesman=salesman)
    if state:
        qs = qs.filter(party__state=state)
    if city:
        qs = qs.filter(party__city=city)

    adj, credited, last_pay = _received_maps()
    rows = []
    for bill in qs:
        received = money(adj.get(bill.pk, ZERO) + credited.get(bill.pk, ZERO))
        balance = money(bill.grand_total - received)
        due = due_on(bill, bill.party)
        rows.append({
            "bill": bill,
            "party": bill.party,
            "bill_no": bill.bill_no,
            "bill_date": bill.bill_date,
            "amount": money(bill.grand_total),
            "received": received,
            "balance": balance,
            "days": (as_of - bill.bill_date).days,
            "not_due": as_of < due,
            "trndate": last_pay.get(bill.pk) or bill.bill_date,
            "salesman": bill.salesman,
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
            items.sort(key=lambda r: (r["bill_date"], r["bill"].pk))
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


def party_summary(rows):
    by = {}
    for r in rows:
        rec = by.setdefault(r["party"].pk, {
            "party": r["party"],
            "station": r["party"].city,
            "amount": ZERO,
            "received": ZERO,
            "balance": ZERO,
        })
        rec["amount"] = money(rec["amount"] + r["amount"])
        rec["received"] = money(rec["received"] + r["received"])
        rec["balance"] = money(rec["balance"] + r["balance"])
    return sorted(by.values(), key=lambda r: r["party"].name.lower())


def aging_summary(rows, buckets):
    labels = aging_labels(buckets)
    n = len(buckets) + 1
    by = {}
    for r in rows:
        rec = by.setdefault(r["party"].pk, {
            "party": r["party"],
            "station": r["party"].city,
            "cells": [ZERO] * n,
            "total": ZERO,
        })
        i = bucket_index(r["days"], buckets)
        rec["cells"][i] = money(rec["cells"][i] + r["balance"])
        rec["total"] = money(rec["total"] + r["balance"])
    return labels, sorted(by.values(), key=lambda r: r["party"].name.lower())


def aging_invoice_rows(rows, buckets):
    labels = aging_labels(buckets)
    n = len(buckets) + 1
    out = []
    for r in rows:
        cells = [ZERO] * n
        i = bucket_index(r["days"], buckets)
        cells[i] = r["balance"]
        out.append({**r, "cells": cells})
    return labels, out


def totals_of(rows, *keys):
    out = {k: ZERO for k in keys}
    for r in rows:
        for k in keys:
            out[k] = money(out[k] + r[k])
    return out


def ledger_period(party, date_from, date_to):
    """Running-balance ledger. Opening is brought forward, not the master OB."""
    from .party_balance import has_docs_through

    rows = party.ledger_rows(date_from=date_from, date_to=date_to, limit=300)
    opening = party.balance_as_of(date_from - timedelta(days=1))
    closing = rows[-1]["balance"] if rows else opening
    before = has_docs_through(party.pk, date_from - timedelta(days=1))
    return {
        "rows": rows,
        "opening": opening,
        "closing": closing,
        "total_dr": sum((r["debit"] for r in rows), ZERO),
        "total_cr": sum((r["credit"] for r in rows), ZERO),
        "show_opening": opening != 0 or before,
    }


def customer_grading(as_of):
    """Sales / outstanding / credit limit / avg billing days / last bill."""
    adj, credited, last_pay = _received_maps()
    bills = (
        Bill.objects.filter(
            bill_date__lte=as_of,
            party__is_active=True,
            party__party_type__in=CUSTOMER_TYPES,
        )
        .select_related("party")
        .order_by("party__name", "bill_date")
    )
    by = {}
    for bill in bills:
        rec = by.setdefault(bill.party_id, {
            "party": bill.party,
            "sales": ZERO,
            "outstanding": ZERO,
            "credit_limit": money(bill.party.credit_limit),
            "day_sum": 0,
            "day_n": 0,
            "last_bill": None,
        })
        if bill.doc_type in Bill.CREDIT_TYPES:
            rec["sales"] = money(rec["sales"] - bill.grand_total)
            continue
        rec["sales"] = money(rec["sales"] + bill.grand_total)
        rec["last_bill"] = bill.bill_date
        paid_on = last_pay.get(bill.pk) or as_of
        rec["day_sum"] += (paid_on - bill.bill_date).days
        rec["day_n"] += 1
        if not bill.is_cash:
            received = money(adj.get(bill.pk, ZERO) + credited.get(bill.pk, ZERO))
            due = money(bill.grand_total - received)
            if due > 0:
                rec["outstanding"] = money(rec["outstanding"] + due)
    rows = []
    for rec in by.values():
        avg = (Decimal(rec["day_sum"]) / Decimal(rec["day_n"])).quantize(Decimal("0.01")) if rec["day_n"] else ZERO
        last = rec["last_bill"]
        rows.append({
            "party": rec["party"],
            "sales": rec["sales"],
            "outstanding": rec["outstanding"],
            "credit_limit": rec["credit_limit"],
            "avg_days": avg,
            "last_bill": last,
            "days_passed": (as_of - last).days if last else 0,
        })
    rows.sort(key=lambda r: r["party"].name.lower())
    return rows
