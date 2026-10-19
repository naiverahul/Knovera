"""FIFO auto-allocation of receipts/payments against open dues.

Manual adjust rows (typed on the voucher, or INTAC accrp on import) stay as
they are. Everything else is rebuilt per party: vouchers oldest first, each
spreading its unallocated amount over the oldest open dues — the master opening
balance first, then bills/purchases by date. Receipts settle sales bills (and a
Dr opening); payments settle purchases (and a Cr opening). Money beyond every
due stays on account and is picked up by the next rebuild when a bill arrives.
"""

from decimal import Decimal
from functools import partial

from django.db import transaction
from django.db.models import Q, Sum

from .models import Party, PartyVoucher, PartyVoucherBillAdjust, PartyVoucherLine

ZERO = Decimal("0")
CENT = Decimal("0.01")
SIDE = {PartyVoucher.Type.RECEIPT: "bill", PartyVoucher.Type.PAYMENT: "purchase"}
MDB_MARK = "[MDB masvoucher "


def party_adjusts(party_id, voucher_ids):
    """Adjust rows settling this party's dues (FK-less rows ride on its vouchers)."""
    return PartyVoucherBillAdjust.objects.filter(
        Q(bill__party_id=party_id)
        | Q(purchase__party_id=party_id)
        | Q(bill__isnull=True, purchase__isnull=True, voucher_id__in=voucher_ids)
    )


def rebuild_party(party_id) -> dict:
    """Drop this party's auto rows and re-spread every voucher's leftover FIFO."""
    stats = {"rows": 0, "amount": ZERO, "on_account": ZERO}
    with transaction.atomic():
        party = Party.objects.select_for_update().filter(pk=party_id).first()
        if party is None:
            return stats
        vids = party.voucher_ids()
        party_adjusts(party.pk, vids).filter(is_auto=True).delete()

        queues = {"bill": [], "purchase": []}
        for row in party.outstanding_bills():
            queues[row["side"]].append({**row, "left": row["due_amt"]})

        manual = dict(
            party_adjusts(party.pk, vids).values("voucher_id")
            .annotate(s=Sum("adjust_amt")).values_list("voucher_id", "s")
        )
        line_amt = dict(
            PartyVoucherLine.objects.filter(party_id=party.pk, voucher_id__in=vids)
            .values("voucher_id").annotate(s=Sum("amount")).values_list("voucher_id", "s")
        )
        lined = set(
            PartyVoucherLine.objects.filter(voucher_id__in=vids).values_list("voucher_id", flat=True)
        )
        new_rows = []
        touched = set()
        vouchers = PartyVoucher.objects.filter(id__in=vids).order_by("voucher_date", "id")
        for v in vouchers.only("id", "voucher_type", "amount", "party_id"):
            if v.pk in lined:
                amount = line_amt.get(v.pk) or ZERO
            else:
                amount = v.amount if v.party_id == party.pk else ZERO
            left = (amount - (manual.get(v.pk) or ZERO)).quantize(CENT)
            for doc in queues[SIDE[v.voucher_type]]:
                if left <= 0:
                    break
                take = min(doc["left"], left)
                if take <= 0:
                    continue
                new_rows.append(PartyVoucherBillAdjust(
                    voucher_id=v.pk, bill=doc["bill"], purchase=doc["purchase"],
                    bill_no=doc["bill_no"], bill_date=doc["bill_date"],
                    bill_amt=doc["bill_amt"], due_amt=doc["left"], adjust_amt=take,
                    is_auto=True,
                ))
                doc["left"] -= take
                left -= take
                touched.add(v.pk)
                stats["amount"] += take
            if left > 0:
                stats["on_account"] += left
        PartyVoucherBillAdjust.objects.bulk_create(new_rows)
        stats["rows"] = len(new_rows)
        _refresh_against(vids)
    return stats


def _refresh_against(voucher_ids):
    """Keep the ledger's 'Against Bill Nos' text in step with the adjust rows.

    Imported vouchers keep INTAC's own text.
    """
    nos = {}
    for vid, no in (
        PartyVoucherBillAdjust.objects.filter(voucher_id__in=voucher_ids)
        .order_by("id").values_list("voucher_id", "bill_no")
    ):
        if no and no not in nos.setdefault(vid, []):
            nos[vid].append(no)
    for v in PartyVoucher.objects.filter(id__in=nos).exclude(note__contains=MDB_MARK).only("id", "against"):
        text = ", ".join(nos[v.pk])[:120]
        if v.against != text:
            PartyVoucher.objects.filter(pk=v.pk).update(against=text)


def rebuild_parties(*party_ids):
    for pid in dict.fromkeys(p for p in party_ids if p):
        rebuild_party(pid)


def schedule(*party_ids):
    """Rebuild after the surrounding transaction commits (bill totals are final by then)."""
    for pid in dict.fromkeys(p for p in party_ids if p):
        transaction.on_commit(partial(rebuild_party, pid))


def voucher_party_ids(voucher) -> list:
    ids = list(voucher.lines.exclude(party_id=None).values_list("party_id", flat=True))
    if voucher.party_id:
        ids.append(voucher.party_id)
    return list(dict.fromkeys(ids))
