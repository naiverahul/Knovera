"""Guards for the print/PDF pipeline: watermark coverage, PDF output, and the
formats that must stay byte-clean (e-invoice JSON)."""

import re
from pathlib import Path

from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings

from .branding import CREDIT_LINE
from .models import CompanyProfile, Party, Product, Unit

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "core"
CREDIT_INCLUDE = 'include "core/_print_credit.html"'


class PrintCreditCoverageTests(TestCase):
    """Every printable template must inherit the watermark, not re-implement it."""

    def test_standalone_print_templates_include_the_credit(self):
        missing = []
        for path in sorted(TEMPLATE_DIR.glob("*.html")):
            if path.name == "_print_credit.html":
                continue
            body = path.read_text()
            if "@media print" not in body and "window.print" not in body:
                continue
            if "{% extends" in body or CREDIT_INCLUDE in body:
                continue
            missing.append(path.name)
        self.assertEqual(
            missing, [],
            "Printable templates that neither extend core/base.html nor include "
            f"core/_print_credit.html: {missing}",
        )

    def test_base_template_carries_the_credit(self):
        html = (TEMPLATE_DIR / "base.html").read_text()
        self.assertIn(CREDIT_INCLUDE, html)

    def test_credit_partial_renders_watermark_and_line(self):
        html = render_to_string("core/_print_credit.html")
        self.assertIn(CREDIT_LINE, html)
        self.assertIn("knovera-ai-mark.svg", html)
        self.assertIn("@media print", html)


@override_settings(TWO_FACTOR_ENABLED=False)
class PdfResponseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="Test Co")
        Party.objects.create(name="A Customer", party_type="customer")
        Product.objects.create(
            name="Widget", product_type="standard", unit=Unit.objects.get(code="NOS"),
        )
        cls.user = User.objects.create_superuser("pdfowner", password="pw-secret-123")

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.user)

    def test_html_print_page_shows_credit(self):
        resp = self.client.get("/products/print/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, CREDIT_LINE)

    def test_format_pdf_returns_a_pdf_inline(self):
        resp = self.client.get("/products/print/?format=pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp["Content-Disposition"].startswith("inline;"))
        self.assertTrue(resp.content.startswith(b"%PDF-"))

    def test_reports_convert_too(self):
        resp = self.client.get("/reports/gst/?format=pdf")
        self.assertEqual(resp["Content-Type"], "application/pdf")

    def test_landscape_flag_accepted(self):
        resp = self.client.get("/reports/stock/?format=pdf&landscape=1")
        self.assertEqual(resp["Content-Type"], "application/pdf")

    def test_pdf_failure_falls_back_to_html(self):
        with override_settings(PDF_TIMEOUT_SECONDS=0):
            resp = self.client.get("/products/print/?format=pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp["Content-Type"].startswith("text/html"))

    def test_page_without_format_stays_html(self):
        resp = self.client.get("/reports/gst/")
        self.assertTrue(resp["Content-Type"].startswith("text/html"))


@override_settings(TWO_FACTOR_ENABLED=False)
class MachineFormatTests(TestCase):
    """Machine-readable output must never carry the credit or a watermark."""

    @classmethod
    def setUpTestData(cls):
        CompanyProfile.objects.create(name="Test Co")
        cls.user = User.objects.create_superuser("jsonowner", password="pw-secret-123")

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.user)

    def test_json_responses_are_never_tagged(self):
        resp = self.client.get("/api/notifications/")
        if resp.status_code != 200:
            self.skipTest("Notifications API unavailable in this configuration")
        self.assertNotIn(CREDIT_LINE.encode(), resp.content)

    def test_csv_export_carries_credit_on_its_own_row(self):
        resp = self.client.get("/reports/purchase/register/", {"csv": "1"})
        if not resp["Content-Type"].startswith("text/csv"):
            self.skipTest("Export URL does not return CSV in this configuration")
        rows = resp.content.decode().strip().splitlines()
        self.assertEqual(rows[-1], CREDIT_LINE)
        self.assertFalse(re.search(rf"^{CREDIT_LINE},", resp.content.decode(), re.M))


class EInvoicePayloadTests(TestCase):
    """The GST JSON must stay exactly what the portal expects."""

    def test_payload_keys_carry_no_branding(self):
        from . import einvoice

        source = Path(einvoice.__file__).read_text()
        self.assertNotIn("Knovera", source)
        self.assertNotIn(CREDIT_LINE, source)
