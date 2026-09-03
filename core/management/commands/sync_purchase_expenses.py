"""Backfill Expense Ledger rows from existing purchase vouchers."""

from django.core.management.base import BaseCommand

from core.expense import sync_purchase_expenses
from core.models import Purchase


class Command(BaseCommand):
    help = "Rebuild purchase-sourced expense ledger rows (idempotent)."

    def handle(self, *args, **options):
        n = 0
        for p in Purchase.objects.exclude(doc_type=Purchase.DocType.CHALLAN).iterator():
            sync_purchase_expenses(p)
            n += 1
        self.stdout.write(f"synced {n} purchase vouchers into expense ledger")
