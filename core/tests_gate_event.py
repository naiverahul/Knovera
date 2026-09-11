"""Idempotent gate scan events and reachability ping."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from .models import (
    CompanyProfile,
    Dispatch,
    DispatchLine,
    GateScanEvent,
    Party,
    Product,
    StockLedger,
    Unit,
    UserAccess,
)


@override_settings(TWO_FACTOR_ENABLED=False, REQUIRE_OWNER_2FA=False)
class GateScanEventTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.party = Party.objects.create(name="Gate Buyer", party_type="customer", state_code="27")
        self.product = Product.objects.create(name="Cable", unit=nos, sale_rate=Decimal("10"))
        self.gate = User.objects.create_user("gate-idemp", password="x")
        UserAccess.objects.create(user=self.gate, keys=["gate"])
        self.office = User.objects.create_user("office-idemp", password="x")
        UserAccess.objects.create(user=self.office, keys=["bills"])
        self.slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(dispatch=self.slip, product=self.product, units=Decimal("3"))
        self.client.force_login(self.gate)

    def test_health_gate_ok_office_forbidden(self):
        r = self.client.get("/api/gate/health/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.client.force_login(self.office)
        self.assertEqual(self.client.get("/api/gate/health/").status_code, 403)

    def test_same_key_replays_without_second_stock_write(self):
        key = "phone-1:evt-1"
        r1 = self.client.post(
            "/api/gate/scan/",
            {"qr_token": self.slip.qr_token, "decoder": "zxing", "device_label": "phone-1"},
            HTTP_IDEMPOTENCY_KEY=key,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["stock_reduced"])
        self.assertFalse(r1.json()["replayed"])
        r2 = self.client.post(
            "/api/gate/scan/",
            {"qr_token": self.slip.qr_token},
            HTTP_IDEMPOTENCY_KEY=key,
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["replayed"])
        self.assertTrue(r2.json()["stock_reduced"])
        self.assertEqual(GateScanEvent.objects.filter(idempotency_key=key).count(), 1)
        self.assertEqual(
            StockLedger.objects.filter(dispatch=self.slip, reason=StockLedger.Reason.DISPATCH).count(),
            1,
        )

    def test_draft_and_cancelled_return_409(self):
        draft = Dispatch.objects.create(
            party=self.party, status=Dispatch.Status.DRAFT, vehicle_number="MH12AB0001",
        )
        DispatchLine.objects.create(dispatch=draft, product=self.product, units=Decimal("1"))
        r = self.client.post("/api/gate/scan/", {"qr_token": draft.qr_token})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json()["ok"])
        cancelled = Dispatch.objects.create(
            party=self.party, status=Dispatch.Status.CANCELLED, vehicle_number="MH12AB0002",
        )
        DispatchLine.objects.create(dispatch=cancelled, product=self.product, units=Decimal("1"))
        r = self.client.post("/api/gate/scan/", {"qr_token": cancelled.qr_token})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json()["ok"])
        self.assertEqual(
            StockLedger.objects.filter(reason=StockLedger.Reason.DISPATCH).count(),
            0,
        )

    def test_unknown_key_already_gated_records_synced_event(self):
        self.assertTrue(self.slip.gate_scan(user=self.gate))
        key = "phone-2:evt-9"
        r = self.client.post(
            "/api/gate/scan/",
            {"qr_token": self.slip.qr_token},
            HTTP_IDEMPOTENCY_KEY=key,
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["already_gated"])
        self.assertFalse(r.json()["stock_reduced"])
        ev = GateScanEvent.objects.get(idempotency_key=key)
        self.assertEqual(ev.result, GateScanEvent.Result.ALREADY_GATED)
        self.assertEqual(ev.dispatch_id, self.slip.pk)
        self.assertEqual(
            StockLedger.objects.filter(dispatch=self.slip, reason=StockLedger.Reason.DISPATCH).count(),
            1,
        )
