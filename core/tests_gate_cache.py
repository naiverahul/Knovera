"""Ed25519 pending-cache snapshot: can_dispatch is inside the signed payload."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .gate_cache import build_snapshot, public_key_b64, verify_snapshot
from .models import CompanyProfile, Dispatch, DispatchLine, Party, Product, Unit, UserAccess


@override_settings(TWO_FACTOR_ENABLED=False, REQUIRE_OWNER_2FA=False)
class GatePendingCacheTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        nos = Unit.objects.get(code="NOS")
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        self.party = Party.objects.create(name="Cache Buyer", party_type="customer", state_code="27")
        self.product = Product.objects.create(name="Wire", unit=nos, sale_rate="10")
        self.gate = User.objects.create_user("gate-cache", password="x")
        UserAccess.objects.create(user=self.gate, keys=["gate"])
        self.office = User.objects.create_user("office-cache", password="x")
        UserAccess.objects.create(user=self.office, keys=["bills"])
        self.slip = Dispatch.objects.create(
            party=self.party, transport_name="Om", vehicle_number="MH12AB1234",
        )
        DispatchLine.objects.create(dispatch=self.slip, product=self.product, units=4)
        self.draft = Dispatch.objects.create(
            party=self.party, status=Dispatch.Status.DRAFT, vehicle_number="MH12AB9999",
        )

    def test_bootstrap_ships_ed25519_pubkey(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/mobile/bootstrap/")
        self.assertEqual(r.status_code, 200)
        key = r.json()["gate_cache_pubkey"]
        self.assertEqual(key, public_key_b64())
        self.assertGreaterEqual(len(key), 40)

    def test_office_forbidden(self):
        self.client.force_login(self.office)
        r = self.client.get("/api/gate/pending-cache/")
        self.assertEqual(r.status_code, 403)

    def test_snapshot_covers_pending_only_and_verifies(self):
        self.client.force_login(self.gate)
        r = self.client.get("/api/gate/pending-cache/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(verify_snapshot(body, public_key_b64()))
        ids = [s["id"] for s in body["slips"]]
        self.assertIn(self.slip.pk, ids)
        self.assertNotIn(self.draft.pk, ids)
        row = next(s for s in body["slips"] if s["id"] == self.slip.pk)
        for field in (
            "id", "slip_no", "qr_token", "party", "vehicle",
            "can_dispatch", "cache_seq", "issued_at", "expires_at",
        ):
            self.assertIn(field, row)
        self.assertTrue(row["can_dispatch"])
        self.assertEqual(row["qr_token"], self.slip.qr_token)
        from datetime import datetime

        self.assertGreater(datetime.fromisoformat(body["expires_at"]), timezone.now())

    def test_tampered_can_dispatch_fails_verify(self):
        snap = build_snapshot([self.slip])
        self.assertTrue(verify_snapshot(snap, public_key_b64()))
        snap["slips"][0]["can_dispatch"] = not snap["slips"][0]["can_dispatch"]
        self.assertFalse(verify_snapshot(snap, public_key_b64()))
