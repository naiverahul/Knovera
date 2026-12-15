"""The ERP gate looks up and gates out Accounts challans through a signed call."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core import signing
from django.test import TestCase, override_settings

from .gate_api import SALT
from .models import CompanyProfile, Dispatch, DispatchLine, Party, Product, StockLedger, Unit


@override_settings(SSO_KEY="k" * 20, REQUIRE_OWNER_2FA=False, TWO_FACTOR_ENABLED=False)
class ErpGateApiTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        party = Party.objects.create(name="Gate Buyer", party_type="customer", state_code="27")
        self.product = Product.objects.create(name="Cable", unit=Unit.objects.get(code="NOS"), sale_rate=Decimal("10"))
        User.objects.create_user("guard", password="x")
        self.slip = Dispatch.objects.create(party=party, transport_name="Om", vehicle_number="MH12AB1234")
        DispatchLine.objects.create(dispatch=self.slip, product=self.product, units=Decimal("3"))

    def call(self, op, code, u="guard", key="k" * 20):
        body = signing.dumps({"op": op, "code": code, "u": u}, key=key, salt=SALT)
        return self.client.post("/api/gate/erp/", body, content_type="text/plain")

    def test_lookup_by_qr_and_number_warns_when_unbilled_but_does_not_block(self):
        for code in (self.slip.qr_token, self.slip.slip_no.lower()):
            r = self.call("lookup", code)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["slip_no"], self.slip.slip_no)
            self.assertTrue(r.json()["warnings"])

    def test_out_takes_stock_once_even_without_invoice(self):
        r = self.call("out", self.slip.qr_token)
        self.assertTrue(r.json()["stock_reduced"])
        again = self.call("out", self.slip.slip_no)
        self.assertFalse(again.json()["stock_reduced"])
        self.assertTrue(again.json()["already_gated"])
        self.assertEqual(StockLedger.objects.filter(dispatch=self.slip, reason="dispatch").count(), 1)

    def test_bad_signature_and_unknown_challan(self):
        self.assertEqual(self.call("lookup", self.slip.slip_no, key="x" * 20).status_code, 403)
        self.assertEqual(self.call("lookup", "NOPE").status_code, 404)

    def test_old_gate_page_sends_people_to_the_erp(self):
        self.client.force_login(User.objects.create_superuser("boss", password="x"))
        r = self.client.get("/gate/")
        self.assertRedirects(r, "/dispatch/gate/", fetch_redirect_response=False)
