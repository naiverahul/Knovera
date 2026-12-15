"""Book menu: three booking types and Dr/Cr ledger."""

import json
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import booking_reports, booking_types
from .models import Booking, CompanyProfile, Party, Product, Purchase, Unit


@override_settings(REQUIRE_OWNER_2FA=False)
class BookingTypesTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="Wire Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.supplier = Party.objects.create(
            name="Mill Co", party_type="supplier", state_code="27", gstin="27HHHHH7777H1Z5",
        )
        self.rod = Product.objects.create(
            name="Copper Rod", goods_type="raw_material", unit=self.kg, code="SPRO00000001",
        )
        self.wire = Product.objects.create(
            name="Wire 1.5", goods_type="finished_goods", unit=self.kg, code="SPRO00000002",
            sale_rate=Decimal("200"),
        )
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.client.force_login(self.user)

    def test_rules_by_goods_type(self):
        self.assertEqual(booking_types.mode_for_product(self.rod), Booking.Mode.CUST_FULL)
        self.assertEqual(booking_types.mode_for_product(self.wire), Booking.Mode.CUST_FG)
        self.assertTrue(booking_types.line_fits(Booking.Mode.SUPPLIER, self.rod))
        self.assertFalse(booking_types.line_fits(Booking.Mode.SUPPLIER, self.wire))
        with self.assertRaises(ValidationError):
            Booking.create_reserved(
                party=self.supplier, mode=Booking.Mode.SUPPLIER,
                lines=[{"product_id": self.wire.pk, "qty": "1", "rate": "1"}],
            )

    def test_menu_and_form(self):
        r = self.client.get(reverse("booking-list"))
        self.assertContains(r, 'id="bookMenu"')
        self.assertContains(r, "Supplier Booking / PO")
        self.assertNotContains(r, '<span class="ico">BK</span>')
        r = self.client.get(reverse("booking-new") + "?mode=cust_fg")
        self.assertContains(r, "Customer Booking")
        products = {p["name"]: p for p in json.loads(r.context["products_json"])}
        self.assertTrue(products["Wire 1.5"]["fits_line"])
        self.assertFalse(products["Copper Rod"]["fits_line"])

    def test_supplier_ledger(self):
        b = Booking.create_reserved(
            party=self.supplier, mode=Booking.Mode.SUPPLIER,
            lines=[{"product_id": self.rod.pk, "qty": "100", "rate": "10"}],
            booking_date=date(2026, 9, 1),
        )
        led = booking_reports.account_ledger(
            Booking.Mode.SUPPLIER, self.supplier.pk, date(2026, 4, 1), date(2027, 3, 31),
        )
        self.assertEqual(led["totals"]["amt_cr"], Decimal("1000.00"))
        self.assertEqual(led["closing"], Decimal("1000.00"))
        r = self.client.get(reverse("booking-account-ledger", args=["supplier"]))
        self.assertContains(r, "Supplier Booking")
        r = self.client.get(reverse("booking-account-ledger", args=["supplier"]) + f"?party={self.supplier.pk}")
        self.assertContains(r, b.booking_no)
