"""Query-count regression for the booking-list FIFO position batch.

``_booking_line_rows`` positions every product on the page. The query count
must stay flat as the number of positioned products grows — no per-SKU /
per-line fan-out (see T0.5).
"""

from decimal import Decimal

from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone

from .models import (
    Booking, BomLine, EntryMode, Party, Product, ProductCategory, StockLedger, Unit,
)


class BookingPositionQueryCountTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.cust = Party.objects.create(
            name="Buyer", party_type="customer", state_code="27",
        )
        self.cat = ProductCategory.objects.create(
            name="FG", code="fg",
            goods_type=ProductCategory.GoodsType.FINISHED_GOODS,
        )
        self._i = 0

    def _seed_one(self):
        i = self._i
        self._i += 1
        rod = Product.objects.create(name=f"Rod {i}", unit=self.kg)
        wire = Product.objects.create(
            name=f"Wire {i}", unit=self.kg, category=self.cat, sale_rate=Decimal("50"),
        )
        BomLine.objects.create(
            finished_product=wire, raw_material=rod, qty_per_unit=Decimal("1.1"),
        )
        StockLedger.objects.create(
            product=wire, delta_kg=Decimal("100"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
        )
        StockLedger.objects.create(
            product=rod, delta_kg=Decimal("50"), delta_units=Decimal("0"),
            reason=StockLedger.Reason.RAW_PURCHASE, entry_mode=EntryMode.MANUAL,
        )
        Booking.create_reserved(
            party=self.cust,
            lines=[{"product_id": wire.pk, "qty": "1000", "rate": "900"}],
            required_date=timezone.localdate(),
        )

    def _measure(self):
        from .views import _booking_line_rows
        bookings = (
            Booking.objects.all()
            .select_related("party")
            .prefetch_related(
                "lines__product__unit", "lines__bill_draws", "lines__purchase_draws",
            )
        )
        with CaptureQueriesContext(connection) as ctx:
            rows = _booking_line_rows(bookings)
        self.assertTrue(rows)
        return len(ctx.captured_queries)

    def test_flat_query_count(self):
        for _ in range(2):
            self._seed_one()
        small = self._measure()
        for _ in range(6):
            self._seed_one()
        big = self._measure()
        # 6 extra FG (each with its own raw + booking) must not add ~6× the
        # queries — set-based lookups keep the marginal cost near zero.
        self.assertLess(
            big - small, 6,
            f"per-SKU fan-out: {small} q for 2 FG, {big} q for 8 FG (delta {big-small})",
        )
