"""Party ledger read model: cached_balance + snapshot/delta.

Transaction tables stay authoritative. This module is the write-time
projection and the as-of reader. Sign convention matches Party.ledger_rows:
positive = party owes us (Dr).
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Case, DecimalField, Exists, F, OuterRef, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

DEC = DecimalField(max_digits=14, decimal_places=2)
DEC0 = Value(Decimal("0"), output_field=DEC)
CENT = Decimal("0.01")

BILL_LEDGER_FIELDS = frozenset({"party", "party_id", "bill_date", "grand_total", "doc_type"})
PURCHASE_LEDGER_FIELDS = frozenset({
    "party", "party_id", "purchase_date", "grand_total", "doc_type",
})
VOUCHER_LEDGER_FIELDS = frozenset({
    "party", "party_id", "voucher_date", "amount", "voucher_type",
})
VOUCHER_LINE_LEDGER_FIELDS = frozenset({"party", "party_id", "amount", "voucher"})


def money(val) -> Decimal:
    return (val or Decimal("0")).quantize(CENT)


def _voucher_line_signed():
    from .models import PartyVoucher

    return Case(
        When(voucher__voucher_type=PartyVoucher.Type.RECEIPT, then=-F("amount")),
        default=F("amount"),
        output_field=DEC,
    )


def _voucher_header_signed():
    from .models import PartyVoucher

    return Case(
        When(voucher_type=PartyVoucher.Type.RECEIPT, then=-F("amount")),
        default=F("amount"),
        output_field=DEC,
    )


def movement_sum(party_id, *, date_from=None, date_to=None) -> Decimal:
    """Signed ledger movement for one party. Same math as Party.ledger_rows."""
    from .models import Bill, PartyVoucher, PartyVoucherLine, Purchase

    bills = Bill.objects.filter(party_id=party_id)
    purchases = Purchase.objects.filter(party_id=party_id)
    lines = PartyVoucherLine.objects.filter(party_id=party_id)
    lined = PartyVoucherLine.objects.filter(party_id=party_id, voucher_id=OuterRef("pk"))
    headers = PartyVoucher.objects.filter(party_id=party_id).filter(~Exists(lined))

    if date_from:
        bills = bills.filter(bill_date__gte=date_from)
        purchases = purchases.filter(purchase_date__gte=date_from)
        lines = lines.filter(voucher__voucher_date__gte=date_from)
        headers = headers.filter(voucher_date__gte=date_from)
    if date_to:
        bills = bills.filter(bill_date__lte=date_to)
        purchases = purchases.filter(purchase_date__lte=date_to)
        lines = lines.filter(voucher__voucher_date__lte=date_to)
        headers = headers.filter(voucher_date__lte=date_to)

    bill_s = bills.aggregate(s=Coalesce(Sum(Bill.signed_total_expr()), DEC0))["s"]
    purch_s = purchases.aggregate(s=Coalesce(Sum(Purchase.signed_expr("grand_total")), DEC0))["s"]
    line_s = lines.aggregate(s=Coalesce(Sum(_voucher_line_signed()), DEC0))["s"]
    head_s = headers.aggregate(s=Coalesce(Sum(_voucher_header_signed()), DEC0))["s"]
    # Purchase.signed_expr is volume (invoice +, debit note −). Party ledger inverts it.
    return money(bill_s - purch_s + line_s + head_s)


def _opening(party_id) -> Decimal:
    from .models import Party

    val = Party.objects.filter(pk=party_id).values_list("opening_balance", flat=True).first()
    return money(val)


def _grouped_sum(qs, expr) -> dict:
    return {
        row["party_id"]: row["s"]
        for row in qs.values("party_id").annotate(s=Coalesce(Sum(expr), DEC0))
    }


def balances_as_of(party_ids, as_of=None) -> dict:
    """Ledger balance per party at end of ``as_of``. Same figure as the party ledger.

    Today or later reads ``cached_balance``. Earlier dates use opening plus
    movements through that day (same terms as ``movement_sum``).
    """
    from .models import Bill, Party, PartyVoucher, PartyVoucherLine, Purchase

    ids = []
    for pid in party_ids:
        if pid and pid not in ids:
            ids.append(pid)
    if not ids:
        return {}

    today = timezone.localdate()
    if as_of is None or as_of >= today:
        return {
            pk: money(bal)
            for pk, bal in Party.objects.filter(pk__in=ids).values_list("pk", "cached_balance")
        }

    openings = dict(Party.objects.filter(pk__in=ids).values_list("pk", "opening_balance"))
    bill_map = _grouped_sum(
        Bill.objects.filter(party_id__in=ids, bill_date__lte=as_of),
        Bill.signed_total_expr(),
    )
    purch_map = _grouped_sum(
        Purchase.objects.filter(party_id__in=ids, purchase_date__lte=as_of),
        Purchase.signed_expr("grand_total"),
    )
    line_map = _grouped_sum(
        PartyVoucherLine.objects.filter(
            party_id__in=ids, voucher__voucher_date__lte=as_of,
        ),
        _voucher_line_signed(),
    )
    lined = PartyVoucherLine.objects.filter(
        party_id=OuterRef("party_id"), voucher_id=OuterRef("pk"),
    )
    head_map = _grouped_sum(
        PartyVoucher.objects.filter(party_id__in=ids, voucher_date__lte=as_of).filter(
            ~Exists(lined)
        ),
        _voucher_header_signed(),
    )
    out = {}
    for pid in ids:
        out[pid] = money(
            (openings.get(pid) or Decimal("0"))
            + (bill_map.get(pid) or Decimal("0"))
            - (purch_map.get(pid) or Decimal("0"))
            + (line_map.get(pid) or Decimal("0"))
            + (head_map.get(pid) or Decimal("0"))
        )
    return out


def balance_as_of(party_id, as_of=None, *, store=False) -> Decimal:
    """Balance at end of ``as_of`` (inclusive). None / future → cached current.

    Snapshots are written on ledger mutations (refresh_cached_balance), not on
    GET. Pass store=True only from a rebuild/write path.
    """
    from .models import Party, PartyBalanceSnapshot

    today = timezone.localdate()
    if as_of is None or as_of >= today:
        val = Party.objects.filter(pk=party_id).values_list("cached_balance", flat=True).first()
        if val is not None:
            return money(val)
        return money(_opening(party_id) + movement_sum(party_id))

    snap = (
        PartyBalanceSnapshot.objects.filter(party_id=party_id, as_of__lte=as_of)
        .order_by("-as_of")
        .first()
    )
    if snap:
        delta_from = snap.as_of + timedelta(days=1)
        bal = money(snap.balance + movement_sum(party_id, date_from=delta_from, date_to=as_of))
    else:
        bal = money(_opening(party_id) + movement_sum(party_id, date_to=as_of))

    if store:
        PartyBalanceSnapshot.objects.update_or_create(
            party_id=party_id, as_of=as_of, defaults={"balance": bal},
        )
    return bal


def refresh_cached_balance(party_id, *, invalidate_from=None, reset_snapshots=False):
    """Recompute cached_balance inside the caller's transaction. Locks the party row."""
    from .models import Party, PartyBalanceSnapshot

    if not party_id:
        return
    with transaction.atomic():
        try:
            party = Party.objects.select_for_update().get(pk=party_id)
        except Party.DoesNotExist:
            return
        if reset_snapshots:
            PartyBalanceSnapshot.objects.filter(party_id=party_id).delete()
        elif invalidate_from:
            PartyBalanceSnapshot.objects.filter(
                party_id=party_id, as_of__gte=invalidate_from,
            ).delete()
        bal = money(party.opening_balance + movement_sum(party_id))
        Party.objects.filter(pk=party_id).update(cached_balance=bal)
        today = timezone.localdate()
        PartyBalanceSnapshot.objects.update_or_create(
            party_id=party_id, as_of=today, defaults={"balance": bal},
        )
        if invalidate_from and invalidate_from < today:
            as_of_bal = money(party.opening_balance + movement_sum(party_id, date_to=invalidate_from))
            PartyBalanceSnapshot.objects.update_or_create(
                party_id=party_id, as_of=invalidate_from, defaults={"balance": as_of_bal},
            )


def touch_party(party_id, *, invalidate_from=None, reset_snapshots=False):
    refresh_cached_balance(
        party_id, invalidate_from=invalidate_from, reset_snapshots=reset_snapshots,
    )


def touch_parties(*party_ids, invalidate_from=None, reset_snapshots=False):
    seen = []
    for pid in party_ids:
        if pid and pid not in seen:
            seen.append(pid)
            touch_party(
                pid, invalidate_from=invalidate_from, reset_snapshots=reset_snapshots,
            )


def ledger_fields_changed(update_fields, watched) -> bool:
    """Skip cache work when a save only touched non-ledger columns (e-invoice, etc.)."""
    if update_fields is None:
        return True
    return bool(watched.intersection(update_fields))


def has_docs_through(party_id, as_of) -> bool:
    from .models import Bill, PartyVoucher, PartyVoucherLine, Purchase

    return (
        Bill.objects.filter(party_id=party_id, bill_date__lte=as_of).exists()
        or Purchase.objects.filter(party_id=party_id, purchase_date__lte=as_of).exists()
        or PartyVoucherLine.objects.filter(
            party_id=party_id, voucher__voucher_date__lte=as_of,
        ).exists()
        or PartyVoucher.objects.filter(party_id=party_id, voucher_date__lte=as_of).exists()
    )


def ar_ap_totals():
    """Active parties: customer Dr → AR, supplier Cr → AP. One scan, no Python walk."""
    from .models import Party

    totals = Party.objects.filter(is_active=True).aggregate(
        rec=Coalesce(
            Sum(
                Case(
                    When(
                        party_type__in=(Party.Type.CUSTOMER, Party.Type.BOTH),
                        cached_balance__gt=0,
                        then=F("cached_balance"),
                    ),
                    default=Value(Decimal("0")),
                    output_field=DEC,
                )
            ),
            DEC0,
        ),
        pay=Coalesce(
            Sum(
                Case(
                    When(
                        party_type__in=(Party.Type.SUPPLIER, Party.Type.BOTH),
                        cached_balance__lt=0,
                        then=F("cached_balance"),
                    ),
                    default=Value(Decimal("0")),
                    output_field=DEC,
                )
            ),
            DEC0,
        ),
    )
    return money(totals["rec"]), money(-totals["pay"])


def rebuild_all():
    from .models import Party

    for pid in Party.objects.values_list("pk", flat=True).iterator():
        refresh_cached_balance(pid, reset_snapshots=True)
