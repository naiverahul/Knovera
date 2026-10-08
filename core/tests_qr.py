"""Dispatch QR print quality, round-trip decode, and concurrent gate_scan lock."""

import io
import threading
import uuid
from decimal import Decimal
from unittest.mock import patch

import qrcode
from django.contrib.auth.models import User
from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .models import CompanyProfile, Dispatch, DispatchLine, Party, Product, StockLedger, Unit, UserAccess
from .qr import (
    BORDER,
    DEFAULT_PRINT_MM,
    QrIntegrityError,
    png_bytes,
    print_size_mm,
    render_pair,
    svg_data_uri,
    tokens_match,
)
from .views import _qr_png_bytes


def _old_png(text: str) -> bytes:
    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@override_settings(TWO_FACTOR_ENABLED=False, REQUIRE_OWNER_2FA=False)
class DispatchQrTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.party = Party.objects.create(name="QR Buyer", party_type="customer", state_code="27")
        self.product = Product.objects.create(name="Sheet", unit=self.nos, sale_rate=Decimal("100"))
        self.user = User.objects.create_user("office-qr", password="x", is_superuser=True)
        self.client.force_login(self.user)
        self.slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(dispatch=self.slip, product=self.product, units=Decimal("4"))

    def test_generator_uses_h_and_border_4(self):
        from . import qr as gate_qr

        code = gate_qr._code(self.slip.qr_token)
        self.assertEqual(code.border, BORDER)
        self.assertEqual(code.border, 4)
        self.assertEqual(code.error_correction, qrcode.constants.ERROR_CORRECT_H)

    def test_empty_payload_rejected(self):
        for bad in ("", "   "):
            with self.assertRaises(QrIntegrityError):
                render_pair(bad)

    def test_png_and_svg_round_trip(self):
        from . import qr as gate_qr

        png, svg = gate_qr.render_pair(self.slip.qr_token)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn(b"<svg", svg)
        self.assertIn(b"#ffffff", svg)
        self.assertEqual(gate_qr.decode_png(png), self.slip.qr_token)
        self.assertTrue(tokens_match(self.slip.qr_token.replace("-", ""), self.slip.qr_token))
        uri = svg_data_uri(self.slip.qr_token)
        self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))

    def test_old_dashed_uuid_still_looks_up(self):
        r = self.client.post("/api/gate/lookup/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["slip_no"], self.slip.slip_no)

    def test_2fa_helper_stays_on_old_generator(self):
        text = "otpauth://totp/Stockflow:office-qr?secret=MFRGGZDF"
        self.assertEqual(_qr_png_bytes(text), _old_png(text))
        self.assertNotEqual(_qr_png_bytes(text), png_bytes(text))

    @override_settings(TWO_FACTOR_ENABLED=True, REQUIRE_OWNER_2FA=False)
    def test_2fa_setup_page_still_png(self):
        r = self.client.get("/security/2fa/setup/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "data:image/png;base64,")
        self.assertNotContains(r, "data:image/svg+xml")

    def test_print_default_50mm_svg_and_slip_no(self):
        r = self.client.get(f"/dispatch/{self.slip.pk}/print/")
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("data:image/svg+xml;base64,", body)
        self.assertIn("width:50mm", body.replace(" ", ""))
        self.assertIn("height:50mm", body.replace(" ", ""))
        self.assertIn('class="qr-slip"', body)
        self.assertIn(self.slip.slip_no, body)
        self.assertIn("@media print", body)

    def test_print_qr_size_presets(self):
        r = self.client.get(f"/dispatch/{self.slip.pk}/print/?qr=75")
        self.assertEqual(r.status_code, 200)
        compact = r.content.decode().replace(" ", "")
        self.assertIn("width:75mm", compact)
        bad = self.client.get(f"/dispatch/{self.slip.pk}/print/?qr=99")
        self.assertIn("width:50mm", bad.content.decode().replace(" ", ""))
        self.assertEqual(print_size_mm("35mm"), 35)
        self.assertEqual(print_size_mm("nope"), DEFAULT_PRINT_MM)

    def test_print_fails_closed_on_mismatch(self):
        with patch("core.qr.decode_png", return_value="not-the-token"):
            r = self.client.get(f"/dispatch/{self.slip.pk}/print/")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn(b"<svg", r.content.lower())
        self.assertIn(b"Print cancelled", r.content)

    def test_office_cannot_gate_scan(self):
        office = User.objects.create_user("office-qr-gate", password="x")
        UserAccess.objects.create(
            user=office,
            keys=["dashboard", "dispatch", "report.dispatch"],
        )
        self.client.force_login(office)
        r = self.client.post("/api/gate/scan/", {"qr_token": self.slip.qr_token})
        self.assertEqual(r.status_code, 403)
        self.slip.refresh_from_db()
        self.assertIsNone(self.slip.gated_at)


@override_settings(TWO_FACTOR_ENABLED=False, REQUIRE_OWNER_2FA=False)
class ConcurrentGateScanTests(TransactionTestCase):
    def _slip(self):
        Unit.ensure_standards()
        nos = Unit.objects.get(code="NOS")
        party = Party.objects.create(name="Lock Buyer", party_type="customer", state_code="27")
        product = Product.objects.create(name="Lock Sheet", unit=nos, sale_rate=Decimal("100"))
        user = User.objects.create_user(f"gate-lock-{uuid.uuid4().hex[:8]}", password="x", is_superuser=True)
        slip = Dispatch.objects.create(party=party, vehicle_number="MH12AB1234")
        DispatchLine.objects.create(dispatch=slip, product=product, units=Decimal("8"))
        return slip, product, user

    def test_two_threads_one_stock_write(self):
        slip, product, user = self._slip()
        pk = slip.pk
        barrier = threading.Barrier(2)
        out = [None, None]

        def worker(idx):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                row = Dispatch.objects.get(pk=pk)
                out[idx] = row.gate_scan(user=user)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(i,)) for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
            self.assertFalse(t.is_alive())

        self.assertEqual(sorted(out), [False, True])
        slip.refresh_from_db()
        self.assertIsNotNone(slip.gated_at)
        self.assertEqual(
            StockLedger.objects.filter(
                dispatch_id=pk, reason=StockLedger.Reason.DISPATCH,
            ).count(),
            1,
        )
        self.assertEqual(product.on_hand, Decimal("-8"))
        self.assertLessEqual((timezone.now() - slip.gated_at).total_seconds(), 30)

    def test_two_http_posts_one_ledger(self):
        slip, product, user = self._slip()
        token = slip.qr_token
        pk = slip.pk
        barrier = threading.Barrier(2)
        codes = [None, None]

        def worker(idx):
            close_old_connections()
            try:
                client = Client()
                client.force_login(user)
                barrier.wait(timeout=5)
                r = client.post(
                    "/api/gate/scan/",
                    {"qr_token": token},
                    HTTP_IDEMPOTENCY_KEY=f"http-{idx}",
                )
                codes[idx] = (r.status_code, r.json().get("stock_reduced"), r.json().get("already_gated"))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(i,)) for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
            self.assertFalse(t.is_alive())

        self.assertEqual({c[0] for c in codes}, {200})
        self.assertEqual(sorted(c[1] for c in codes), [False, True])
        slip.refresh_from_db()
        self.assertIsNotNone(slip.gated_at)
        self.assertEqual(
            StockLedger.objects.filter(
                dispatch_id=pk, reason=StockLedger.Reason.DISPATCH,
            ).count(),
            1,
        )
        self.assertEqual(product.on_hand, Decimal("-8"))
