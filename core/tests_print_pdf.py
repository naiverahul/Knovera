"""Guards for the print/PDF pipeline: watermark coverage, PDF output, and CSV credit."""

import re
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from . import pdf
from .branding import CREDIT_PREFIX, credit_line
from .middleware import PdfRenderMiddleware
from .models import CompanyProfile, Party, Product, Unit
from .pdf import PdfError

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "core"
CREDIT_INCLUDE = 'include "core/_print_credit.html"'
FAKE_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n%%EOF\n"


class PrintCreditCoverageTests(SimpleTestCase):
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

    def test_credit_partial_renders_watermark_and_line(self):
        html = render_to_string("core/_print_credit.html", {"company_name": "Test Co"})
        self.assertIn(CREDIT_PREFIX, html)
        self.assertIn("Made Using Orflax ERP for Test Co", html)
        self.assertIn("orflax-mark.svg", html)
        self.assertIn("@media print", html)
        self.assertIn("@page{margin:10mm}", html)
        self.assertIn("9pt", html)
        self.assertIn('window.orflaxPdfUrl(), "_blank", "noopener,noreferrer"', html)
        self.assertIn('data-pdf-landscape', html)

    def test_bill_sheet_uses_named_page_so_credit_margin_does_not_win(self):
        css = (Path(__file__).resolve().parent / "static" / "core" / "billsheet.css").read_text()
        self.assertIn("page:bill-sheet", css)
        self.assertIn("@page bill-sheet{size:A4;margin:0}", css)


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
        cls.user = User.objects.create_user(
            "pdfowner", is_staff=True, is_superuser=True,
        )

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.user)

    def test_html_print_page_shows_credit(self):
        resp = self.client.get("/products/print/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Made Using Orflax ERP for Test Co")
        self.assertTrue(resp["Content-Type"].startswith("text/html"))

    @patch("core.middleware.pdf.html_to_pdf", return_value=FAKE_PDF)
    def test_format_pdf_returns_a_pdf_inline(self, convert):
        resp = self.client.get("/products/print/?format=pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp["Content-Disposition"].startswith("inline;"))
        self.assertTrue(resp.content.startswith(b"%PDF-"))
        convert.assert_called_once()
        self.assertFalse(convert.call_args.args[1].landscape)

    @patch("core.middleware.pdf.html_to_pdf", return_value=FAKE_PDF)
    def test_landscape_flag_accepted(self, convert):
        resp = self.client.get("/reports/stock/?format=pdf&landscape=1")
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(convert.call_args.args[1].landscape)

    @patch("core.middleware.pdf.html_to_pdf", side_effect=PdfError("engine down"))
    def test_pdf_failure_falls_back_to_html(self, convert):
        resp = self.client.get("/products/print/?format=pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp["Content-Type"].startswith("text/html"))
        self.assertContains(resp, "window.print()")
        convert.assert_called_once()


class PdfWorkerFailureTests(SimpleTestCase):
    @override_settings(PDF_TIMEOUT_SECONDS=1)
    @patch("playwright.sync_api.sync_playwright", side_effect=RuntimeError("no browser"))
    def test_browser_startup_failure_returns_immediately(self, start):
        worker = pdf._Worker()
        with self.assertRaisesRegex(PdfError, "no browser"):
            worker.convert("<html></html>", pdf.PdfOptions())
        start.assert_called_once()


class CsvCreditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        CompanyProfile.objects.create(name="Test Co")

    def test_csv_middleware_appends_credit_row(self):
        def view(request):
            return HttpResponse(
                "Date,Bill No,Bill Amount,Tax,Party,Product,Qty,Net Rate\r\n",
                content_type="text/csv",
            )

        resp = PdfRenderMiddleware(view)(RequestFactory().get("/csv"))
        rows = resp.content.decode().strip().splitlines()
        self.assertEqual(resp["Content-Type"].split(";")[0], "text/csv")
        self.assertEqual(rows[-1], credit_line("Test Co"))
        self.assertEqual(rows[0].split(",")[0], "Date")
        self.assertFalse(re.search(rf"^{re.escape(CREDIT_PREFIX)},", resp.content.decode(), re.M))

    def test_credit_line_uses_company_name(self):
        self.assertEqual(
            credit_line("ORFLAX (INDIA) PVT. LTD."),
            "Made Using Orflax ERP for ORFLAX (INDIA) PVT. LTD.",
        )
        self.assertEqual(credit_line(), "Made Using Orflax ERP for Test Co")
