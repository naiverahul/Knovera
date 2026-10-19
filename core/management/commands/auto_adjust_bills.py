"""Back-fill FIFO bill adjustment for every past receipt/payment.

Manual adjusts (typed on the voucher, or INTAC accrp) are kept. Each party's
leftover money is spread oldest-first: opening balance, then bills/purchases.
Dry-run by default; pass --apply to commit.
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from core import auto_adjust
from core.models import Party, PartyVoucherBillAdjust


class Rollback(Exception):
    pass


class Command(BaseCommand):
    help = "FIFO-allocate unadjusted receipts/payments to the oldest open bills/purchases."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Commit. Without it the run is rolled back.")
        parser.add_argument("--party", type=int, action="append", help="Only this party id (repeatable).")

    def handle(self, *args, **opts):
        parties = Party.objects.filter(
            Q(vouchers__isnull=False) | Q(voucher_lines__isnull=False) | ~Q(opening_balance=0)
        ).distinct().order_by("name")
        if opts["party"]:
            parties = parties.filter(pk__in=opts["party"])
        before = PartyVoucherBillAdjust.objects.filter(is_auto=True).count()
        total_rows = 0
        total_amt = auto_adjust.ZERO
        total_left = auto_adjust.ZERO
        total_trim = auto_adjust.ZERO
        try:
            with transaction.atomic():
                for party in parties:
                    s = auto_adjust.rebuild_party(party.pk)
                    if s["rows"] or s["on_account"] or s.get("trimmed"):
                        self.stdout.write(
                            f"{party.name[:40]:40}  adjusted {s['amount']:>14,.2f} in {s['rows']:>4} rows"
                            f"   left on account {s['on_account']:>14,.2f}"
                            f"   over-adjust trimmed {s.get('trimmed', 0):>12,.2f}"
                        )
                    total_rows += s["rows"]
                    total_amt += s["amount"]
                    total_left += s["on_account"]
                    total_trim += s.get("trimmed", 0)
                self.stdout.write(
                    f"\nAuto rows before {before} → after {total_rows}. "
                    f"Adjusted ₹{total_amt:,.2f}; ₹{total_left:,.2f} stays on account (no open dues); "
                    f"₹{total_trim:,.2f} trimmed from over-adjusted bills."
                )
                if not opts["apply"]:
                    raise Rollback
        except Rollback:
            self.stdout.write(self.style.WARNING("DRY-RUN — rolled back. Re-run with --apply to save."))
        else:
            self.stdout.write(self.style.SUCCESS("Applied."))
