"""Load INTAC Access .mdb masters + opening balances into Stockflow.

    ./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb --dry-run
    ./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb
    ./.venv/bin/python manage.py import_intac /path/to/Ledger1.mdb --stock-machine NTC-PC

Does not replay historical bills / purchases / receipts. Closing ledger
figures become party opening balances. Dispatch, customised products, and
bill PDF layouts do not exist in INTAC — those are seeded empty / default.
"""

from django.core.management.base import BaseCommand, CommandError

from core.intac_import import import_intac


class Command(BaseCommand):
    help = "Import INTAC .mdb masters + opening balances (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("mdb", help="Path to INTAC Ledger1.mdb (or company .mdb)")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Parse and apply inside a rolled-back transaction.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Import even if Stockflow already has parties without INTAC keys.",
        )
        parser.add_argument(
            "--stock-machine",
            default="",
            help="Stkval partname to take opening qty from (e.g. NTC-PC). Omit = skip stock.",
        )
        parser.add_argument(
            "--negative-stock",
            action="store_true",
            help="Allow negative INTAC stock as adjustment-out. Default skips those rows.",
        )

    def handle(self, *args, **opts):
        try:
            result = import_intac(
                opts["mdb"],
                dry_run=opts["dry_run"],
                force=opts["force"],
                stock_machine=opts["stock_machine"],
                include_negative_stock=opts["negative_stock"],
            )
        except FileNotFoundError as exc:
            raise CommandError(str(exc)) from exc
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc

        prefix = "DRY-RUN " if opts["dry_run"] else ""
        self.stdout.write(self.style.SUCCESS(f"{prefix}INTAC import"))
        for line in result.summary_lines():
            self.stdout.write(f"  {line}")
        for warn in result.warnings:
            self.stdout.write(self.style.WARNING(f"  ! {warn}"))
        self.stdout.write(
            "Verify receivables/payables against the INTAC party ledger "
            "to the rupee before go-live. Historical vouchers stay in the .mdb."
        )
