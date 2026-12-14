"""Copy masters and factory stock from Orflax ERP, and send voucher stock back.

Run every minute by orflax-erp-sync.timer. Safe to rerun: it posts only differences.
"""

from django.core.management.base import BaseCommand, CommandError

from core import erp_sync


class Command(BaseCommand):
    help = "Sync parties, products and stock with Orflax ERP (needs STOCKFLOW_ERP_DB_NAME)."

    def add_arguments(self, parser):
        parser.add_argument("--masters-only", action="store_true", help="Skip stock.")

    def handle(self, *args, **options):
        if not erp_sync.configured():
            raise CommandError("STOCKFLOW_ERP_DB_NAME is not set.")
        result = erp_sync.run(stock=not options["masters_only"])
        for note in result.notes:
            self.stdout.write(f"  {note}")
        self.stdout.write(str(result))
