"""Import a ledger file exported from the office's previous accounting package.

    manage.py import_ledger Sample_DB/Ledger1.mdb --dry-run
    manage.py import_ledger Sample_DB/Ledger1.mdb --history
    manage.py import_ledger Sample_DB/Ledger1.mdb --stock-station NTC-PC

Masters only by default: accounts, products, compositions, company details and
the bill series, with each party's closing figure as its opening balance.
With ``--history`` every voucher in the file is replayed as the equivalent
Stockflow document, and each party's opening balance falls back to whatever the
old file itself held as opening.
"""

from django.core.management.base import BaseCommand, CommandError

from core import ledger_migration


class Command(BaseCommand):
    help = "Import masters (and optionally full voucher history) from a legacy ledger file."

    def add_arguments(self, parser):
        parser.add_argument("path", help="Path to the .mdb ledger file")
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Do everything inside a transaction that is rolled back at the end.",
        )
        parser.add_argument(
            "--history", action="store_true",
            help="Also replay every bill, purchase, receipt, payment and stock movement.",
        )
        parser.add_argument(
            "--force", action="store_true",
            help="Import even if this database already holds hand-entered parties.",
        )
        parser.add_argument(
            "--stock-station", default="",
            help=(
                "Workstation name to read the opening stock cache from (e.g. NTC-PC). "
                "Ignored with --history, which derives stock from the vouchers."
            ),
        )
        parser.add_argument(
            "--negative-stock", action="store_true",
            help="Keep negative opening stock rows instead of skipping them.",
        )

    def handle(self, *args, **opts):
        try:
            result = ledger_migration.run(
                opts["path"],
                dry_run=opts["dry_run"],
                force=opts["force"],
                with_history=opts["history"],
                stock_station=opts["stock_station"],
                include_negative_stock=opts["negative_stock"],
            )
        except (FileNotFoundError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc

        heading = "Ledger import" + (" with full history" if opts["history"] else " (masters only)")
        if opts["dry_run"]:
            heading = f"DRY-RUN — {heading}, nothing was saved"
        self.stdout.write(self.style.SUCCESS(heading))
        for line in result.summary_lines():
            self.stdout.write(f"  {line}")

        for warning in result.warnings[:20]:
            self.stdout.write(self.style.WARNING(f"  ! {warning}"))
        if len(result.warnings) > 20:
            self.stdout.write(
                self.style.WARNING(f"  ! …and {len(result.warnings) - 20} more warnings")
            )

        for name, expected, got in result.mismatches[:20]:
            self.stdout.write(
                self.style.ERROR(f"  ✗ {name}: file says ₹{expected}, we show ₹{got}")
            )
        if len(result.mismatches) > 20:
            self.stdout.write(
                self.style.ERROR(f"  ✗ …and {len(result.mismatches) - 20} more")
            )

        if not opts["history"]:
            self.stdout.write(
                "Only masters and opening balances were imported. Re-run with "
                "--history to bring the bills, purchases, receipts and stock across."
            )
