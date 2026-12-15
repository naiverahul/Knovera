"""Book menu: three booking types, which products each takes, and the Dr/Cr ledger."""

import json
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse

from . import booking_reports, booking_types
from .models import Booking, Product
from .tests_booking_column import BookingColumnBase


class BookingTypeRuleTests(BookingColumnBase):
    def setUp(self):
        super().setUp()
        self.rod.erp_category = "raw_cu"
        self.al_rod.erp_category = "raw_al"
        self.bare.erp_category = "wip_bare"
        self.compound.erp_category = "wip_compound"
        self.wire.erp_category = "finished"
        for p in (self.rod, self.al_rod, self.bare, self.compound, self.wire):
            p.save(update_fields=["erp_category"])
        self.brass = Product.objects.create(
            name="Brass Rod", stage=Product.Stage.RAW, unit=self.kg, erp_category="raw_al",
        )
        self.spares = Product.objects.create(
            name="Die Oil", stage=Product.Stage.PACKING, unit=self.kg, erp_category="consumable",
        )

    def test_supplier_po_takes_raw_metal_and_consumables_not_wire(self):
        for p in (self.rod, self.al_rod, self.brass, self.spares):
            self.po(p, "10", "5")
        with self.assertRaisesMessage(ValidationError, "Wire 1.5 Red"):
            self.po(self.wire, "10", "5")

    def test_copper_booking_takes_copper_rod_only(self):
        self.rod_booking("100", "800")
        with self.assertRaisesMessage(ValidationError, "Brass Rod"):
            Booking.create_reserved(
                party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
                materials=[{"product_id": self.brass.pk, "qty": "5", "rate": "1"}],
            )

    def test_customer_booking_takes_compound_and_finished(self):
        self.fg_booking(self.compound, "10", "90")
        self.fg_booking(self.wire, "10", "200")
        with self.assertRaises(ValidationError):
            self.fg_booking(self.rod, "10", "800")

    def test_unsynced_product_is_not_restricted(self):
        self.wire.erp_category = ""
        self.wire.save(update_fields=["erp_category"])
        self.po(self.wire, "10", "5")

    def test_labels_and_book_link_default(self):
        self.assertEqual(booking_types.category_label(self.brass), "Raw metal (except copper)")
        self.assertEqual(booking_types.mode_for_product(self.rod), Booking.Mode.CUST_FULL)
        self.assertEqual(booking_types.mode_for_product(self.wire), Booking.Mode.CUST_FG)
        self.assertEqual(booking_types.mode_for_product(self.spares), Booking.Mode.SUPPLIER)
        r = self.client.get(reverse("booking-new") + f"?product={self.spares.pk}")
        self.assertContains(r, 'data-mode="supplier" checked')

    def test_form_lists_only_fitting_products(self):
        r = self.client.get(reverse("booking-new") + "?mode=cust_fg")
        products = {p["name"]: p for p in json.loads(r.context["products_json"])}
        self.assertTrue(products["Wire 1.5 Red"]["fits_line"])
        self.assertFalse(products["Brass Rod"]["fits_line"])


class BookingAccountLedgerTests(BookingColumnBase):
    def test_supplier_ledger_credits_booking_debits_purchase(self):
        b = self.po(self.al_rod, "400", "10", on=date(2026, 9, 1))
        self.post_purchase(self.al_rod, "100", "10", booking_line=b.lines.get().pk)
        led = booking_reports.account_ledger(
            Booking.Mode.SUPPLIER, self.supplier.pk, date(2026, 4, 1), date(2027, 3, 31),
        )
        self.assertEqual([r["doc"] for r in led["rows"]], [f"Booking {b.booking_no}", "Purchase S-1"])
        self.assertEqual(led["totals"]["amt_cr"], Decimal("4000.00"))
        self.assertEqual(led["totals"]["amt_dr"], Decimal("1000.00"))
        self.assertEqual(led["closing"], Decimal("3000.00"))
        self.assertEqual(led["by_product"][0]["closing"], Decimal("300.000"))

    def test_opening_folds_rows_before_from(self):
        self.po(self.al_rod, "100", "10", on=date(2026, 5, 1))
        self.po(self.al_rod, "50", "10", on=date(2026, 9, 1))
        led = booking_reports.account_ledger(
            Booking.Mode.SUPPLIER, self.supplier.pk, date(2026, 6, 1), date(2027, 3, 31),
        )
        self.assertEqual(led["opening"], Decimal("1000.00"))
        self.assertEqual(len(led["rows"]), 1)
        self.assertEqual(led["closing"], Decimal("1500.00"))

    def test_pages_render(self):
        b = self.fg_booking(self.wire, "10", "200")
        r = self.client.get(reverse("booking-account-ledger", args=["customer"]))
        self.assertContains(r, "Customer Booking")
        self.assertContains(r, "Wire Buyer")
        r = self.client.get(reverse("booking-account-ledger", args=["customer"]) + f"?party={self.customer.pk}")
        self.assertContains(r, b.booking_no)
        r = self.client.get(reverse("booking-account-ledger", args=["copper"]))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.client.get(reverse("booking-account-ledger", args=["nope"])).status_code, 404)


class BookMenuTests(BookingColumnBase):
    def test_book_is_top_menu_not_toolbar(self):
        html = self.client.get(reverse("booking-list")).content.decode()
        self.assertIn('id="bookMenu"', html)
        for label in ("Supplier Booking / PO", "Copper Booking", "Customer Booking"):
            self.assertIn(label, html)
        self.assertNotIn('<span class="ico">BK</span>', html)
        self.assertNotIn("Book (Booking)", html)

    def test_list_filters_by_type(self):
        po = self.po(self.al_rod, "10", "5")
        fg = self.fg_booking(self.wire, "10", "200")
        r = self.client.get(reverse("booking-list") + "?mode=supplier")
        self.assertContains(r, po.booking_no)
        self.assertNotContains(r, fg.booking_no)
