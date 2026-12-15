"""Copper Sale vs Finished Sale: which screen opens, which bookings each may draw."""

import re
import shutil
import subprocess
import tempfile
from decimal import Decimal

from django.urls import reverse

from .models import Bill, Booking, Dispatch, DispatchLine, PurchaseChargeAccount
from .tests_booking_column import BookingColumnBase

SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


class SaleTypeTests(BookingColumnBase):
    def post(self, sale, *args, kind="invoice", **kw):
        data = self.bill_data(*args, **kw)
        data["sale"] = sale
        data["kind"] = kind
        return self.client.post(f"/bills/new/?kind={kind}&source=blank&sale={sale}", data)

    def test_screens(self):
        r = self.client.get(reverse("bill-new") + "?sale=finished")
        self.assertTemplateUsed(r, "core/bill_new_choice.html")
        self.assertContains(r, "Link to a dispatch slip")
        self.assertContains(r, "sale=finished")
        r = self.client.get(reverse("bill-new") + "?sale=finished&source=blank")
        self.assertTemplateUsed(r, "core/bill_form_simple.html")
        self.assertContains(r, "Finished Sales Invoice")
        self.assertContains(r, "tickChallans")
        r = self.client.get(reverse("bill-new") + "?sale=finished&source=link")
        self.assertTemplateUsed(r, "core/bill_link_slip.html")
        self.assertContains(r, 'name="sale"')
        r = self.client.get(reverse("bill-new") + "?sale=finished&kind=credit&source=blank")
        self.assertTemplateUsed(r, "core/bill_form_simple.html")
        self.assertContains(r, "Finished Credit Note")
        r = self.client.get(reverse("bill-new") + "?sale=copper&source=blank")
        self.assertTemplateUsed(r, "core/bill_form.html")
        self.assertContains(r, "Copper Sales Invoice")

    def test_finished_sale_saves_and_draws_customer_booking(self):
        bk = self.fg_booking(self.wire, "100", "210")
        line = bk.lines.get()
        r = self.post("finished", self.wire, "40", "210", booking_line=line.pk)
        self.assertEqual(r.status_code, 302, r.content[:800])
        bill = Bill.objects.latest("pk")
        self.assertEqual(bill.sale_type, Bill.SALE_FINISHED)
        self.assertEqual(bill.grand_total, Decimal("8400.00"))
        line.refresh_from_db()
        self.assertEqual(line.remaining_qty(), Decimal("60"))
        r = self.client.get(reverse("bill-edit", args=[bill.pk]))
        self.assertTemplateUsed(r, "core/bill_form_simple.html")

    def test_finished_sale_refuses_copper_booking(self):
        bk = Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.wire.pk, "qty": "50", "rate": "900"}],
            materials=[{"product_id": self.rod.pk, "qty": "100", "rate": "800"}],
        )
        r = self.post("finished", self.wire, "10", "900", booking_line=bk.lines.get().pk)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Finished Sale draws Customer Bookings only")
        self.assertFalse(Bill.objects.exists())

    def test_new_copper_sale_refuses_customer_booking(self):
        bk = self.fg_booking(self.wire, "100", "210")
        r = self.post("copper", self.wire, "10", "210", booking_line=bk.lines.get().pk)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bill it as a Finished Sale")

    def test_default_is_copper(self):
        r = self.client.post("/bills/new/?kind=invoice&source=blank", self.bill_data(self.wire, "5", "200"))
        self.assertEqual(r.status_code, 302, r.content[:800])
        self.assertEqual(Bill.objects.latest("pk").sale_type, Bill.SALE_COPPER)

    def test_totals_with_discount_and_charge_match_copper_screen(self):
        PurchaseChargeAccount.ensure_defaults()
        acct = PurchaseChargeAccount.objects.filter(is_active=True, is_tax=False).first()
        extra = {
            "lines-0-discount_percent": "5", "lines-0-gst_percent": "18",
            "charges-TOTAL_FORMS": "1", "charges-0-id": "", "charges-0-charge_account": str(acct.pk),
            "charges-0-percent": "0", "charges-0-before_after": "after", "charges-0-add_less": "add",
            "charges-0-amount": "200",
        }
        totals = []
        for sale in ("finished", "copper"):
            r = self.post(sale, self.compound, "100", "90", extra=extra)
            self.assertEqual(r.status_code, 302, r.content[:800])
            b = Bill.objects.latest("pk")
            totals.append((b.taxable, b.tax_amount, b.grand_total))
        self.assertEqual(totals[0], totals[1])
        self.assertEqual(totals[0][0], Decimal("8550.00"))

    def test_finished_credit_note_is_full_return(self):
        inv = self.post("finished", self.wire, "20", "200")
        self.assertEqual(inv.status_code, 302, inv.content[:800])
        original = Bill.objects.latest("pk")
        extra = {"against_bill": str(original.pk), "doc_type": "CRN", "reel_return": ""}
        r = self.post("finished", self.wire, "5", "200", kind="credit", extra=extra)
        self.assertEqual(r.status_code, 302, r.content[:800])
        note = Bill.objects.latest("pk")
        self.assertEqual(note.sale_type, Bill.SALE_FINISHED)
        self.assertEqual(note.reel_return, "full")
        self.assertEqual(note.doc_type, Bill.DocType.CREDIT_NOTE)

    def test_menu_links_open_choice_screen(self):
        html = self.client.get(reverse("bill-list")).content.decode()
        self.assertIn("?sale=finished\"", html)
        self.assertNotIn("sale=finished&amp;source=blank", html)

    def test_finished_sale_links_challan_without_second_slip(self):
        slip = Dispatch.objects.create(party=self.customer, transport_name="Om", vehicle_number="MH12AB1234")
        DispatchLine.objects.create(dispatch=slip, product=self.wire, units=Decimal("3"), rate=Decimal("200"))
        r = self.client.get(reverse("bill-new") + "?sale=finished&source=link")
        self.assertContains(r, slip.slip_no)
        data = self.bill_data(self.wire, "3", "200")
        data.update({"sale": "finished", "kind": "invoice", "link_slip": str(slip.pk)})
        r = self.client.post("/bills/new/?kind=invoice&source=blank&sale=finished", data)
        self.assertEqual(r.status_code, 302, r.content[:800])
        bill = Bill.objects.latest("pk")
        self.assertEqual(bill.sale_type, Bill.SALE_FINISHED)
        self.assertEqual(bill.dispatch_id, slip.pk)
        self.assertEqual(Dispatch.objects.count(), 1)

    def test_lists_filter_by_type(self):
        self.post("finished", self.wire, "1", "200")
        self.client.post("/bills/new/?kind=invoice&source=blank", self.bill_data(self.bare, "1", "1500"))
        r = self.client.get(reverse("bill-list") + "?sale=finished")
        self.assertEqual(len(r.context["bills"]), 1)
        self.assertEqual(r.context["bills"][0].sale_type, Bill.SALE_FINISHED)
        r = self.client.get(reverse("report-sales") + "?sale=copper")
        self.assertEqual(r.status_code, 200)

    def test_options_filter_by_mode(self):
        self.fg_booking(self.wire, "10", "200")
        Booking.create_reserved(
            party=self.customer, mode=Booking.Mode.CUST_FULL,
            lines=[{"product_id": self.wire.pk, "qty": "5", "rate": "900"}], materials=[],
        )
        modes = {o["mode"] for o in self.options(self.customer, self.wire, mode="cust_fg")}
        self.assertEqual(modes, {"cust_fg"})
        modes = {o["mode"] for o in self.options(self.customer, self.wire, exclude_mode="cust_fg")}
        self.assertEqual(modes, {"cust_full"})

    def test_simple_screen_script_parses(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        for url in ("?sale=finished&source=blank", "?sale=finished&kind=credit&source=blank"):
            html = self.client.get(reverse("bill-new") + url).content.decode()
            for block in (b for b in SCRIPT.findall(html) if b.strip()):
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
                    fh.write(block)
                out = subprocess.run([node, "--check", fh.name], capture_output=True, text=True)
                self.assertEqual(out.returncode, 0, out.stderr)
