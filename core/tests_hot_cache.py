"""Hot Redis/LocMem snapshots: dashboard and booking picker skip Postgres on hit."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import (
    Booking, CompanyProfile, Party, Product, Unit, UserAccess,
)


def _sql(ctx) -> str:
    return " ".join(q["sql"].lower() for q in ctx.captured_queries)


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class DashboardHotCacheTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("dash-hot", password="x", is_superuser=True)
        self.client.force_login(self.user)
        cache.clear()

    def test_second_dashboard_hit_skips_kpi_queries(self):
        r1 = self.client.get("/")
        self.assertEqual(r1.status_code, 200)
        first_value = r1.context["stock_value"]
        with CaptureQueriesContext(connection) as ctx:
            r2 = self.client.get("/")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.context["stock_value"], first_value)
        sql = _sql(ctx)
        self.assertNotIn("core_stockledger", sql)
        self.assertNotIn("core_dispatch", sql)
        self.assertNotIn("sum(", sql)

    def test_write_busts_dashboard_cache(self):
        r1 = self.client.get("/")
        self.assertEqual(r1.status_code, 200)
        nos = Unit.objects.get(code="NOS")
        Product.objects.create(name="Hot FG", unit=nos, sale_rate=Decimal("10"), cached_stock=Decimal("5"))
        r2 = self.client.get("/")
        self.assertEqual(r2.context["stock_value"], Decimal("50"))


@override_settings(REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class BookingPickerHotCacheTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.user = User.objects.create_user("book-hot", password="x")
        UserAccess.objects.create(user=self.user, keys=["bookings", "bills"])
        self.party = Party.objects.create(name="Hot Buyer", party_type="customer", state_code="27")
        self.rm = Product.objects.create(name="Hot Copper", unit=kg)
        self.fg = Product.objects.create(name="Hot Wire", unit=kg)
        Booking.create_reserved(
            party=self.party, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.rm.pk, "qty": "100", "rate": "10"}],
        )
        Booking.create_reserved(
            party=self.party, mode=Booking.Mode.CUST_FG,
            lines=[{"product_id": self.fg.pk, "qty": "5", "rate": "120"}],
        )
        self.client.force_login(self.user)
        cache.clear()

    def test_second_balance_hit_skips_booking_tables(self):
        url = reverse("booking-material-balances")
        r1 = self.client.get(url, {"party_id": self.party.pk, "product_id": self.rm.pk})
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["ok"])
        with CaptureQueriesContext(connection) as ctx:
            r2 = self.client.get(url, {"party_id": self.party.pk, "product_id": self.rm.pk})
        self.assertEqual(r2.json(), r1.json())
        sql = _sql(ctx)
        self.assertNotIn("core_bookingmaterial", sql)
        self.assertNotIn("core_customermaterialusage", sql)

    def test_second_standing_hit_skips_booking_tables(self):
        url = reverse("booking-standing")
        r1 = self.client.get(url, {"party_id": self.party.pk})
        self.assertEqual(r1.status_code, 200)
        with CaptureQueriesContext(connection) as ctx:
            r2 = self.client.get(url, {"party_id": self.party.pk})
        self.assertEqual(r2.json(), r1.json())
        sql = _sql(ctx)
        self.assertNotIn("core_bookingmaterial", sql)
        self.assertNotIn("core_bookingline", sql)
