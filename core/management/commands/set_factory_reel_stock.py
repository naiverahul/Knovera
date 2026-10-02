"""Set factory reel balances to the physical count sheet."""

from django.core.management.base import BaseCommand

from core.returnable import align_factory_reel_stock, factory_reel_rows


class Command(BaseCommand):
    help = "Set plant reel qty and weight to the physical factory sheet."

    def handle(self, *args, **opts):
        posted = align_factory_reel_stock()
        self.stdout.write(f"Posted {posted} reel balance row(s).")
        for row in factory_reel_rows():
            self.stdout.write(
                f"{row['size']:>4}  {row['qty']:>6}  {row['type']}  {row['weight']}"
            )
