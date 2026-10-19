"""Explain the Cash Balance and move bank-looking 'cash' vouchers to Bank.

A voucher is treated as bank when its narration / reference / note mentions
NEFT, RTGS, IMPS, UPI, cheque, transfer etc. (same rule as migrate_mdb), or it
carries a cheque/UTR reference at all.
Dry-run by default; pass --apply to commit.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from core.management.commands.migrate_mdb import bank_mode
from core.models import BankAccount, PartyVoucher

MDB_MARK = "[MDB masvoucher "


def total(qs):
    return qs.aggregate(s=Sum("amount"))["s"] or Decimal("0")


class Command(BaseCommand):
    help = "Break down Cash Balance and reclassify cash vouchers whose text says NEFT/UPI/cheque to Bank."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Commit. Without it nothing changes.")
        parser.add_argument("--bank", default="", help="Bank code or name to post them to (default: first active bank).")
        parser.add_argument("--top", type=int, default=15, help="How many biggest cash vouchers to list.")

    def handle(self, *args, **opts):
        cash = PartyVoucher.objects.filter(deposit=PartyVoucher.Deposit.CASH)
        rec = cash.filter(voucher_type=PartyVoucher.Type.RECEIPT)
        pay = cash.filter(voucher_type=PartyVoucher.Type.PAYMENT)
        imp = cash.filter(note__contains=MDB_MARK)
        w = self.stdout.write
        w(f"Cash Balance now: ₹{PartyVoucher.cash_balance():,.2f}")
        w(f"  cash receipts  {rec.count():>5}  ₹{total(rec):>16,.2f}")
        w(f"  cash payments  {pay.count():>5}  ₹{total(pay):>16,.2f}")
        w(f"  of which INTAC-imported: receipts ₹{total(imp.filter(voucher_type='receipt')):,.2f}, "
          f"payments ₹{total(imp.filter(voucher_type='payment')):,.2f}")

        w(f"\nBiggest {opts['top']} cash vouchers:")
        for v in cash.select_related("party").order_by("-amount")[: opts["top"]]:
            w(f"  {v.voucher_no:14} {v.voucher_date}  {v.voucher_type:8} ₹{v.amount:>14,.2f}  "
              f"{v.display_account[:30]:30}  {self._text(v)[:50]}")

        moves = []
        for v in cash.prefetch_related("lines"):
            ref = v.reference.strip()
            mode = bank_mode(self._text(v)) or ("cheque" if ref.isdigit() else "neft" if ref else "")
            if mode:
                moves.append((v, mode))
        moved_r = sum((v.amount for v, _ in moves if v.voucher_type == "receipt"), Decimal("0"))
        moved_p = sum((v.amount for v, _ in moves if v.voucher_type == "payment"), Decimal("0"))
        w(f"\nBank-looking cash vouchers: {len(moves)} (receipts ₹{moved_r:,.2f}, payments ₹{moved_p:,.2f})")
        for v, mode in moves[:50]:
            w(f"  {v.voucher_no:14} {v.voucher_date}  {v.voucher_type:8} ₹{v.amount:>14,.2f}  → {mode:6} {self._text(v)[:50]}")
        if len(moves) > 50:
            w(f"  … and {len(moves) - 50} more")
        w(f"Cash Balance after move: ₹{PartyVoucher.cash_balance() - moved_r + moved_p:,.2f}")

        if not opts["apply"]:
            w(self.style.WARNING("DRY-RUN — nothing changed. Re-run with --apply to move them to Bank."))
            return
        bank = self._bank(opts["bank"])
        with transaction.atomic():
            for v, mode in moves:
                v.deposit = PartyVoucher.Deposit.BANK
                v.mode = mode
                v.bank = bank
                v.save(update_fields=["deposit", "mode", "bank"])
        w(self.style.SUCCESS(f"Moved {len(moves)} vouchers to {bank.display_label}."))

    @staticmethod
    def _text(v):
        bits = [v.reference, v.against, v.note.replace(MDB_MARK, "")]
        bits += [line.narration for line in v.lines.all()]
        return " ".join(b for b in bits if b)

    @staticmethod
    def _bank(key):
        qs = BankAccount.objects.filter(is_active=True)
        if key:
            bank = qs.filter(code__iexact=key).first() or qs.filter(name__icontains=key).first()
            if bank is None:
                raise CommandError(f"No active bank matching {key!r}.")
            return bank
        bank = qs.order_by("sort_order", "id").first()
        if bank is None:
            raise CommandError("No active bank account. Add one under Masters → Bank.")
        return bank
