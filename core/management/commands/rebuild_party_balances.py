"""Recompute Party.cached_balance and snapshots from the transaction log."""

from django.core.management.base import BaseCommand

from core.party_balance import rebuild_all


class Command(BaseCommand):
    help = "Rebuild every party's cached_balance from bills, purchases, and vouchers."

    def handle(self, *args, **opts):
        rebuild_all()
        self.stdout.write(self.style.SUCCESS("Rebuilt party cached balances."))
