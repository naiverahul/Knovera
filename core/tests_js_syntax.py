"""Rendered bill/dispatch form JS must parse — the entry screens are script-heavy."""

import re
import shutil
import subprocess
import tempfile
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import (
    CompanyProfile, Party, PackingMaterial, Product, ProductCategory, Unit,
)

SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


@override_settings(REQUIRE_OWNER_2FA=False)
class EntryScreenScriptTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        CompanyProfile.objects.create(name="ORFLAX", gstin="27AAAAA0000A1Z5", state_code="27")
        user = User.objects.create_user("js", password="x", is_superuser=True)
        self.client.force_login(user)
        Party.objects.create(name="Acme", party_type=Party.Type.CUSTOMER, state_code="27")
        cat = ProductCategory.objects.create(name="Fin", code="fin-js", goods_type="finished_goods")
        Product.objects.create(
            name="Copper 223", unit=Unit.objects.get(code="KG"), category=cat,
            sale_rate=Decimal("100"),
        )

    def _check(self, url):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        html = self.client.get(url).content.decode()
        blocks = [b for b in SCRIPT.findall(html) if b.strip()]
        self.assertTrue(blocks)
        for i, body in enumerate(blocks):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
                fh.write(body)
                path = fh.name
            proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"{url} script #{i}: {proc.stderr[:400]}")

    def test_bill_form_scripts_parse(self):
        self._check(reverse("bill-new") + "?source=blank")

    def test_dispatch_form_scripts_parse(self):
        self._check(reverse("dispatch-new"))
