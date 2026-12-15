"""Per-line Booking column on sale and purchase vouchers.

Covers the options endpoint (which bookings each stage lists), the default
FIFO pick, rate pre-fill + override logging, and draw / restore on save, edit
and delete.
"""

import json
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    AppNotification, Bill, Booking, CompanyProfile, CustomerMaterialUsage, EntryMode,
    Party, Product, Purchase, PurchaseLine, StockLedger, Unit,
)

S = Product.Stage


@override_settings(REQUIRE_OWNER_2FA=False)
class BookingColumnBase(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.customer = Party.objects.create(
            name="Wire Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E1Z5",
        )
        self.other = Party.objects.create(
            name="Other Buyer", party_type="customer", state_code="27", gstin="27EEEEE4444E2Z4",
        )
        self.supplier = Party.objects.create(
            name="Mill Co", party_type="supplier", state_code="27", gstin="27HHHHH7777H1Z5",
        )
        self.rod = Product.objects.create(
            name="Copper Rod 8mm", stage=S.RAW, metal="copper", unit=self.kg,
        )
        self.al_rod = Product.objects.create(
            name="Aluminium Rod", stage=S.RAW, metal="aluminium", unit=self.kg,
        )
        self.bare = Product.objects.create(
            name="Bare Copper 1.5", stage=S.BARE, metal="copper", unit=self.kg,
            sale_rate=Decimal("1500"),
        )
        self.compound = Product.objects.create(
            name="PVC Compound FR", stage=S.COMPOUND, unit=self.kg, sale_rate=Decimal("90"),
        )
        self.wire = Product.objects.create(
            name="Wire 1.5 Red", stage=S.FINISHED, metal="copper", unit=self.kg,
            sale_rate=Decimal("200"),
        )
        self.wire2 = Product.objects.create(
            name="Wire 2.5 Blue", stage=S.FINISHED, metal="copper", unit=self.kg,
            sale_rate=Decimal("300"),
        )
        for p in (self.compound, self.wire, self.wire2, self.bare):
            StockLedger.objects.create(
                product=p, delta_units=Decimal("5000"), delta_kg=Decimal("0"),
                reason=StockLedger.Reason.PRODUCTION, entry_mode=EntryMode.MANUAL,
            )
        self.user = User.objects.create_user("office", password="x", is_superuser=True)
        self.client.force_login(self.user)

    # -- helpers
    def rod_booking(self, qty="500", rate="1441", on=None, party=None):
        return Booking.create_reserved(
            party=party or self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.rod.pk, "qty": qty, "rate": rate}],
            booking_date=on,
        )

    def fg_booking(self, product, qty, rate, on=None, party=None):
        return Booking.create_reserved(
            party=party or self.customer, mode=Booking.Mode.CUST_FG,
            lines=[{"product_id": product.pk, "qty": qty, "rate": rate}],
            booking_date=on,
        )

    def po(self, product, qty, rate, on=None):
        return Booking.create_reserved(
            party=self.supplier, kind=Booking.Kind.PURCHASE,
            lines=[{"product_id": product.pk, "qty": qty, "rate": rate}],
            booking_date=on,
        )

    def options(self, party, product, kind="sale", **extra):
        r = self.client.get(reverse("booking-options"), {
            "party_id": party.pk, "product_id": product.pk, "kind": kind, **extra,
        })
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["options"]

    def bill_data(self, product, qty, rate, *, booking_line="", unit="KG", extra=None, line_id="", party=None):
        data = {
            "party": str((party or self.customer).pk),
            "bill_date": timezone.localdate().isoformat(),
            "bill_no": "",
            "tax_amount": "0",
            "doc_type": "INV",
            "kind": "invoice",
            "sales_account": "SALE A/C",
            "apply_round_off": "on",
            "declared_amount": "0",
            "supply_type": "B2B",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1" if line_id else "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
            "lines-0-id": line_id,
            "lines-0-description": product.name,
            "lines-0-product": str(product.pk),
            "lines-0-units": str(qty),
            "lines-0-unit_label": unit,
            "lines-0-rate": str(rate),
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-hsn_code": "",
            "lines-0-sort_order": "0",
            "lines-0-components": "[]",
            "lines-0-rate_calc": "",
            "lines-0-booking_line": str(booking_line),
        }
        if booking_line and not line_id:
            from .models import BookingLine
            mode = BookingLine.objects.filter(pk=booking_line).values_list("booking__mode", flat=True).first()
            if mode == Booking.Mode.CUST_FG:
                data["sale"] = Bill.SALE_FINISHED
        data.update(extra or {})
        return data

    def post_bill(self, *args, **kw):
        r = self.client.post("/bills/new/?kind=invoice&source=blank", self.bill_data(*args, **kw))
        self.assertEqual(r.status_code, 302, r.content[:600])
        self.assertNotIn("login", r["Location"], r["Location"])
        return Bill.objects.latest("pk")

    def purchase_data(self, product, qty, rate, *, booking_line="", extra=None, line_id=""):
        data = {
            "party": str(self.supplier.pk),
            "purchase_date": "2026-09-20",
            "supplier_bill_no": "S-1",
            "gst_percent": "0",
            "tax_amount": "0",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1" if line_id else "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-id": line_id,
            "lines-0-product": str(product.pk),
            "lines-0-qty": str(qty),
            "lines-0-rate": str(rate),
            "lines-0-discount_percent": "0",
            "lines-0-gst_percent": "0",
            "lines-0-booking_line": str(booking_line),
            "charges-TOTAL_FORMS": "0",
            "charges-INITIAL_FORMS": "0",
            "charges-MIN_NUM_FORMS": "0",
            "charges-MAX_NUM_FORMS": "1000",
        }
        data.update(extra or {})
        return data

    def post_purchase(self, *args, **kw):
        r = self.client.post("/purchases/new/", self.purchase_data(*args, **kw))
        self.assertEqual(r.status_code, 302, r.content[:600])
        self.assertNotIn("login", r["Location"], r["Location"])
        return Purchase.objects.latest("pk")


class BookingOptionsTests(BookingColumnBase):
    def test_bare_wire_lists_copper_rod_bookings_by_weight(self):
        older = self.rod_booking("300", "1441", on=date(2026, 8, 1))
        newer = self.rod_booking("200", "1500", on=date(2026, 9, 1))
        # Not applicable: another party, aluminium rod, a finished-wire booking.
        self.rod_booking("100", "1300", party=self.other)
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL, lines=[],
            materials=[{"product_id": self.al_rod.pk, "qty": "50", "rate": "300"}],
        )
        self.fg_booking(self.wire, "40", "210")
        opts = self.options(self.customer, self.bare)
        self.assertEqual([o["booking_no"] for o in opts], [older.booking_no, newer.booking_no])
        self.assertTrue(all(o["source"] == "material" for o in opts))
        self.assertTrue(all(o["product_id"] == self.rod.pk for o in opts))
        self.assertEqual(opts[0]["unit"], "KG")
        self.assertEqual(Decimal(opts[0]["remaining"]), Decimal("300.000"))
        self.assertEqual(Decimal(opts[0]["rate"]), Decimal("1441.00"))

    def test_compound_lists_compound_bookings_only(self):
        b = self.fg_booking(self.compound, "800", "95")
        self.rod_booking("100", "1441")
        self.fg_booking(self.wire, "10", "210")
        opts = self.options(self.customer, self.compound)
        self.assertEqual([o["booking_no"] for o in opts], [b.booking_no])
        self.assertEqual(opts[0]["source"], "line")

    def test_finished_wire_lists_only_its_own_bookings_never_rod(self):
        self.rod_booking("500", "1441")
        mine = self.fg_booking(self.wire, "60", "210", on=date(2026, 8, 1))
        mine2 = self.fg_booking(self.wire, "40", "215", on=date(2026, 9, 1))
        self.fg_booking(self.wire2, "25", "310")
        opts = self.options(self.customer, self.wire)
        self.assertEqual([o["booking_no"] for o in opts], [mine.booking_no, mine2.booking_no])
        self.assertTrue(all(o["product_id"] == self.wire.pk for o in opts))
        self.assertTrue(all(o["source"] == "line" for o in opts))

    def test_rod_booking_not_listed_for_non_bare_non_rod_products(self):
        self.rod_booking("500", "1441")
        self.assertEqual(self.options(self.customer, self.wire), [])
        self.assertEqual(self.options(self.customer, self.compound), [])

    def test_exhausted_booking_not_listed(self):
        b = self.fg_booking(self.wire, "10", "210")
        self.post_bill(self.wire, "10", "210", booking_line=b.lines.get().pk)
        self.assertEqual(self.options(self.customer, self.wire), [])

    def test_purchase_lists_supplier_pos_for_product(self):
        first = self.po(self.al_rod, "400", "10", on=date(2026, 8, 1))
        second = self.po(self.al_rod, "500", "11", on=date(2026, 9, 1))
        self.po(self.rod, "100", "12")
        opts = self.options(self.supplier, self.al_rod, kind="purchase")
        self.assertEqual([o["booking_no"] for o in opts], [first.booking_no, second.booking_no])
        # A sale-side request for the supplier sees none of it.
        self.assertEqual(self.options(self.supplier, self.al_rod, kind="sale"), [])

    def test_options_exclude_this_vouchers_own_draw(self):
        b = self.fg_booking(self.wire, "100", "210")
        bl = b.lines.get()
        bill = self.post_bill(self.wire, "30", "210", booking_line=bl.pk)
        self.assertEqual(Decimal(self.options(self.customer, self.wire)[0]["remaining"]), Decimal("70.000"))
        again = self.options(self.customer, self.wire, exclude_bill=bill.pk)
        self.assertEqual(Decimal(again[0]["remaining"]), Decimal("100.000"))

    def test_endpoint_validation(self):
        url = reverse("booking-options")
        self.assertEqual(self.client.get(url, {"party_id": self.customer.pk}).status_code, 400)
        self.assertEqual(self.client.get(url, {
            "party_id": self.customer.pk, "product_id": 999999,
        }).status_code, 404)
        self.assertEqual(self.client.get(url, {
            "party_id": self.customer.pk, "product_id": self.wire.pk, "kind": "nope",
        }).status_code, 400)
        self.client.logout()
        self.assertIn(self.client.get(url, {
            "party_id": self.customer.pk, "product_id": self.wire.pk,
        }).status_code, (401, 403))

    def test_option_order_gives_fifo_default(self):
        newer = self.fg_booking(self.wire, "40", "215", on=date(2026, 9, 1))
        older = self.fg_booking(self.wire, "60", "210", on=date(2026, 8, 1))
        opts = self.options(self.customer, self.wire)
        self.assertEqual(opts[0]["booking_no"], older.booking_no)
        self.assertEqual(opts[1]["booking_no"], newer.booking_no)


class SaleBookingDrawTests(BookingColumnBase):
    def test_finished_line_draws_picked_booking_and_delete_restores(self):
        b = self.fg_booking(self.wire, "100", "210")
        bl = b.lines.get()
        bill = self.post_bill(self.wire, "40", "210", booking_line=bl.pk)
        self.assertEqual(bill.lines.get().booking_line_id, bl.pk)
        self.assertEqual(bl.remaining_qty(), Decimal("60"))
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.PARTIAL)

        # edit down to 10 -> 90 left
        line = bill.lines.get()
        r = self.client.post(f"/bills/{bill.pk}/?mode=edit", self.bill_data(
            self.wire, "10", "210", booking_line=bl.pk, line_id=line.pk,
            extra={"bill_no": bill.bill_no},
        ))
        self.assertEqual(r.status_code, 302, r.content[:300])
        self.assertEqual(bl.remaining_qty(), Decimal("90"))

        r = self.client.post(f"/bills/{bill.pk}/delete/")
        self.assertIn(r.status_code, (200, 302))
        self.assertFalse(Bill.objects.filter(pk=bill.pk).exists())
        self.assertEqual(bl.remaining_qty(), Decimal("100"))
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.Status.CONFIRMED)

    def test_picked_second_booking_is_drawn_not_oldest(self):
        older = self.fg_booking(self.wire, "50", "210", on=date(2026, 8, 1))
        newer = self.fg_booking(self.wire, "50", "220", on=date(2026, 9, 1))
        bill = self.post_bill(self.wire, "20", "220", booking_line=newer.lines.get().pk)
        self.assertEqual(bill.lines.get().booking_line_id, newer.lines.get().pk)
        self.assertEqual(older.lines.get().remaining_qty(), Decimal("50"))
        self.assertEqual(newer.lines.get().remaining_qty(), Decimal("30"))

    def test_bare_line_draws_copper_rod_booking_and_delete_restores(self):
        self.rod_booking("500", "1441")
        before = Booking.customer_material_balances(self.customer.pk, [self.rod.pk])[self.rod.pk]["remaining"]
        self.assertEqual(before, Decimal("500.000"))
        bill = self.post_bill(self.bare, "120", "1500")
        used = CustomerMaterialUsage.objects.filter(bill_line__bill=bill, product=self.rod)
        self.assertEqual(sum((u.qty for u in used), Decimal("0")), Decimal("120"))
        after = Booking.customer_material_balances(self.customer.pk, [self.rod.pk])[self.rod.pk]["remaining"]
        self.assertEqual(after, Decimal("380.000"))
        # the option list reflects the draw
        self.assertEqual(Decimal(self.options(self.customer, self.bare)[0]["remaining"]), Decimal("380.000"))

        self.client.post(f"/bills/{bill.pk}/delete/")
        restored = Booking.customer_material_balances(self.customer.pk, [self.rod.pk])[self.rod.pk]["remaining"]
        self.assertEqual(restored, Decimal("500.000"))
        self.assertEqual(Decimal(self.options(self.customer, self.bare)[0]["remaining"]), Decimal("500.000"))

    def test_finished_wire_does_not_draw_copper_rod(self):
        self.rod_booking("500", "1441")
        b = self.fg_booking(self.wire, "100", "210")
        self.post_bill(self.wire, "40", "210", booking_line=b.lines.get().pk)
        left = Booking.customer_material_balances(self.customer.pk, [self.rod.pk])[self.rod.pk]["remaining"]
        self.assertEqual(left, Decimal("500.000"))
        self.assertFalse(CustomerMaterialUsage.objects.filter(product=self.rod).exists())

    def test_line_labels_show_booking_for_linked_and_copper_lines(self):
        from .booking_options import line_labels

        b = self.fg_booking(self.wire, "100", "210")
        bill = self.post_bill(self.wire, "10", "210", booking_line=b.lines.get().pk)
        self.assertEqual(line_labels(bill, Booking.Kind.SALE), {
            str(bill.lines.get().pk): b.booking_no,
        })
        rod = self.rod_booking("500", "1441")
        bare_bill = self.post_bill(self.bare, "50", "1500")
        labels = line_labels(bare_bill, Booking.Kind.SALE)
        self.assertEqual(labels, {str(bare_bill.lines.get().pk): rod.booking_no})

    def test_rate_override_on_line_is_logged_once(self):
        b = self.fg_booking(self.wire, "100", "210")
        bl = b.lines.get()
        bill = self.post_bill(self.wire, "10", "199", booking_line=bl.pk)
        notes = AppNotification.objects.filter(action="RATE_OVERRIDE", entity_id=str(bill.pk))
        self.assertEqual(notes.count(), 1)
        n = notes.get()
        self.assertIn("199.00", n.message)
        self.assertIn("210.00", n.message)
        self.assertIn(b.booking_no, n.message)
        # saving again unchanged does not repeat it
        line = bill.lines.get()
        self.client.post(f"/bills/{bill.pk}/?mode=edit", self.bill_data(
            self.wire, "10", "199", booking_line=bl.pk, line_id=line.pk,
            extra={"bill_no": bill.bill_no},
        ))
        self.assertEqual(notes.count(), 1)

    def test_booked_rate_is_not_an_override(self):
        b = self.fg_booking(self.wire, "100", "210")
        bill = self.post_bill(self.wire, "10", "210", booking_line=b.lines.get().pk)
        self.assertFalse(AppNotification.objects.filter(action="RATE_OVERRIDE", entity_id=str(bill.pk)).exists())

    def test_copper_override_notes_are_logged(self):
        rod = self.rod_booking("500", "1441")
        note = json.dumps([{
            "product": self.bare.code, "booking_no": rod.booking_no,
            "booked_rate": "1441.00", "rate": "1400.00",
        }])
        bill = self.post_bill(self.bare, "50", "1500", extra={"booking_rate_notes": note})
        n = AppNotification.objects.get(action="RATE_OVERRIDE", entity_id=str(bill.pk))
        self.assertIn("1400.00", n.message)
        self.assertIn("1441.00", n.message)
        self.assertIn(rod.booking_no, n.message)


class PurchaseBookingTests(BookingColumnBase):
    def test_picked_po_is_drawn_then_delete_restores(self):
        first = self.po(self.al_rod, "400", "10", on=date(2026, 8, 1))
        second = self.po(self.al_rod, "500", "11", on=date(2026, 9, 1))
        sbl = second.lines.get()
        pur = self.post_purchase(self.al_rod, "100", "11", booking_line=sbl.pk)
        self.assertEqual(pur.lines.get().booking_line_id, sbl.pk)
        self.assertEqual(sbl.remaining_qty(), Decimal("400"))
        self.assertEqual(first.lines.get().remaining_qty(), Decimal("400"))
        # the option list reflects it
        opts = self.options(self.supplier, self.al_rod, kind="purchase")
        left = {o["booking_no"]: Decimal(o["remaining"]) for o in opts}
        self.assertEqual(left[second.booking_no], Decimal("400.000"))

        self.client.post(f"/purchases/{pur.pk}/delete/")
        self.assertFalse(Purchase.objects.filter(pk=pur.pk).exists())
        self.assertEqual(sbl.remaining_qty(), Decimal("500"))

    def test_edit_qty_restores_difference(self):
        b = self.po(self.al_rod, "400", "10")
        bl = b.lines.get()
        pur = self.post_purchase(self.al_rod, "100", "10", booking_line=bl.pk)
        line = pur.lines.get()
        r = self.client.post(f"/purchases/{pur.pk}/?mode=edit", self.purchase_data(
            self.al_rod, "40", "10", booking_line=bl.pk, line_id=line.pk,
        ))
        self.assertEqual(r.status_code, 302, r.content[:300])
        self.assertEqual(bl.remaining_qty(), Decimal("360"))

    def test_no_booking_choice_skips_auto_allocation(self):
        b = self.po(self.al_rod, "400", "10")
        bl = b.lines.get()
        pur = self.post_purchase(
            self.al_rod, "100", "10", extra={"lines-0-no_booking": "on"},
        )
        self.assertIsNone(pur.lines.get().booking_line_id)
        self.assertEqual(bl.remaining_qty(), Decimal("400"))

    def test_blank_booking_still_auto_allocates_without_flag(self):
        b = self.po(self.al_rod, "400", "10")
        bl = b.lines.get()
        pur = self.post_purchase(self.al_rod, "100", "10")
        self.assertEqual(pur.lines.get().booking_line_id, bl.pk)
        self.assertEqual(bl.remaining_qty(), Decimal("300"))

    def test_purchase_rate_override_is_logged(self):
        b = self.po(self.al_rod, "400", "10")
        bl = b.lines.get()
        pur = self.post_purchase(self.al_rod, "100", "9", booking_line=bl.pk)
        n = AppNotification.objects.get(action="RATE_OVERRIDE", entity_id=str(pur.pk))
        self.assertEqual(n.entity_type, "purchase")
        self.assertIn("9.00", n.message)
        self.assertIn("10.00", n.message)

    def test_purchase_line_labels(self):
        from .booking_options import line_labels

        b = self.po(self.al_rod, "400", "10")
        pur = self.post_purchase(self.al_rod, "100", "10", booking_line=b.lines.get().pk)
        self.assertEqual(line_labels(pur, Booking.Kind.PURCHASE), {
            str(pur.lines.get().pk): b.booking_no,
        })


class BookingColumnPageTests(BookingColumnBase):
    def test_sale_page_has_column_and_no_floating_panel(self):
        r = self.client.get("/bills/new/?source=blank")
        self.assertContains(r, 'id="eBooking"')
        self.assertContains(r, "<th style=\"width:")  # grid header exists
        self.assertContains(r, "Booking</th>")
        self.assertContains(r, "core/booking_col.js")
        self.assertContains(r, "BOOKING_OPTIONS_URL")
        self.assertNotContains(r, "This customer's booked copper")
        self.assertNotContains(r, 'id="materialBalanceBox"')
        self.assertNotContains(r, 'id="bookedCopperHint"')

    def test_purchase_page_has_column_and_no_floating_panel(self):
        r = self.client.get("/purchases/new/")
        self.assertContains(r, 'id="eBooking"')
        self.assertContains(r, "Booking</th>")
        self.assertContains(r, "core/booking_col.js")
        self.assertNotContains(r, 'id="bookedCopperHint"')

    def test_notes_have_no_booking_column(self):
        r = self.client.get("/purchases/new/?kind=debit")
        self.assertNotContains(r, 'id="eBooking"')
        r = self.client.get("/bills/new/?kind=credit&source=blank")
        self.assertNotContains(r, 'id="eBooking"')

    def test_saved_voucher_page_carries_labels(self):
        b = self.fg_booking(self.wire, "100", "210")
        bill = self.post_bill(self.wire, "10", "210", booking_line=b.lines.get().pk)
        r = self.client.get(f"/bills/{bill.pk}/")
        self.assertContains(r, b.booking_no)
        po = self.po(self.al_rod, "400", "10")
        pur = self.post_purchase(self.al_rod, "10", "10", booking_line=po.lines.get().pk)
        r = self.client.get(f"/purchases/{pur.pk}/")
        self.assertContains(r, po.booking_no)
