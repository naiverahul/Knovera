"""Print average purchase cost for products (weighted by qty)."""

from datetime import datetime

from django.core.management.base import BaseCommand, CommandError

from core.costing import average_raw_cost, bom_unit_cost, unit_cost
from core.models import Product


class Command(BaseCommand):
    help = "Print weighted-average purchase cost (and BOM roll-up) for products."

    def add_arguments(self, parser):
        parser.add_argument("--code", help="Product code (omit = all active with price history)")
        parser.add_argument("--as-of", help="YYYY-MM-DD — ignore later price rows")
        parser.add_argument("--from", dest="date_from", help="YYYY-MM-DD — ignore earlier price rows")

    def handle(self, *args, **opts):
        as_of = _parse(opts.get("as_of"))
        date_from = _parse(opts.get("date_from"))
        code = (opts.get("code") or "").strip().upper()
        if code:
            try:
                products = [Product.objects.get(code__iexact=code)]
            except Product.DoesNotExist as exc:
                raise CommandError(f"No product {code}") from exc
        else:
            products = list(
                Product.objects.filter(is_active=True, price_history__isnull=False)
                .distinct()
                .order_by("code")
            )
        if not products:
            self.stdout.write("No products with price history.")
            return
        self.stdout.write(
            f"{'Code':<16} {'Name':<28} {'Avg buy':>12} {'BOM cost':>12} {'Unit cost':>12}"
        )
        for p in products:
            avg = average_raw_cost(p, as_of=as_of, date_from=date_from)
            bom = bom_unit_cost(p, as_of=as_of)
            uc = unit_cost(p, as_of=as_of)
            self.stdout.write(
                f"{p.code:<16} {p.name[:28]:<28} {avg:>12} {bom:>12} {uc:>12}"
            )


def _parse(raw):
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise CommandError(f"Bad date {raw!r} — use YYYY-MM-DD") from exc
