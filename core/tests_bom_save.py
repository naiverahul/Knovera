"""Saving a composition row must not 500 when qty is left blank."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from .models import BomLine, Product, Unit


def _post(client, url, *, name, unit, raw="", qty="", pk_fields=None):
    data = {
        "product_type": "standard",
        "party": "",
        "category": "",
        "goods_type": "finished_goods",
        "name": name,
        "unit": str(unit),
        "unit_weight_kg": "",
        "hsn_code": "",
        "gst_percent": "0",
        "is_active": "on",
        "bom_lines-TOTAL_FORMS": "1",
        "bom_lines-INITIAL_FORMS": "0",
        "bom_lines-MIN_NUM_FORMS": "0",
        "bom_lines-MAX_NUM_FORMS": "1000",
        "bom_lines-0-id": "",
        "bom_lines-0-raw_material": raw,
        "bom_lines-0-qty_per_unit": qty,
    }
    if pk_fields:
        data.update(pk_fields)
    return client.post(url, data)


@override_settings(REQUIRE_OWNER_2FA=False)
class BomSaveTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.user = User.objects.create_user("bom-owner", password="x", is_superuser=True)
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.user)
        self.copper = Product.objects.create(
            name="Copper 16 No.", unit=self.kg, goods_type=Product.GoodsType.RAW_MATERIAL,
        )

    def test_blank_composition_saves(self):
        r = _post(self.client, "/products/new/", name="Copper Box", unit=self.kg.pk)
        self.assertEqual(r.status_code, 302, r.content[:500])
        saved = Product.objects.get(name="Copper Box")
        self.assertFalse(saved.bom_lines.exists())

    def test_raw_material_without_qty_does_not_500(self):
        before = Product.objects.count()
        r = _post(
            self.client, "/products/new/",
            name="Copper 356/014", unit=self.kg.pk,
            raw=str(self.copper.pk), qty="",
        )
        self.assertEqual(r.status_code, 200, r.content[:500])
        self.assertContains(r, "Add qty.")
        self.assertContains(r, 'class="ptab-panel active" id="tab-comp"')
        self.assertEqual(Product.objects.count(), before)
        self.assertFalse(BomLine.objects.exists())

    def test_raw_material_with_qty_saves(self):
        r = _post(
            self.client, "/products/new/",
            name="Copper 356/014", unit=self.kg.pk,
            raw=str(self.copper.pk), qty="2.5",
        )
        self.assertEqual(r.status_code, 302, r.content[:500])
        saved = Product.objects.get(name="Copper 356/014")
        line = saved.bom_lines.get()
        self.assertEqual(line.raw_material_id, self.copper.pk)
        self.assertEqual(line.qty_per_unit, Decimal("2.5000"))

    def test_edit_without_qty_keeps_existing_product(self):
        box = Product.objects.create(
            name="Copper 356/014", unit=self.kg, goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        r = _post(
            self.client, f"/products/{box.pk}/edit/?mode=edit",
            name="Copper 356/014", unit=self.kg.pk,
            raw=str(self.copper.pk), qty="",
        )
        self.assertEqual(r.status_code, 200, r.content[:500])
        self.assertContains(r, "Add qty.")
        box.refresh_from_db()
        self.assertFalse(box.bom_lines.exists())

    def test_existing_line_qty_update_saves(self):
        box = Product.objects.create(
            name="Copper 356/014", unit=self.kg, goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        line = BomLine.objects.create(
            finished_product=box, raw_material=self.copper, qty_per_unit=Decimal("1"),
        )
        r = _post(
            self.client, f"/products/{box.pk}/edit/?mode=edit",
            name="Copper 356/014", unit=self.kg.pk,
            pk_fields={
                "bom_lines-TOTAL_FORMS": "2",
                "bom_lines-INITIAL_FORMS": "1",
                "bom_lines-0-id": str(line.pk),
                "bom_lines-0-raw_material": str(self.copper.pk),
                "bom_lines-0-qty_per_unit": "2.5",
                "bom_lines-1-id": "",
                "bom_lines-1-raw_material": "",
                "bom_lines-1-qty_per_unit": "",
            },
        )
        self.assertEqual(r.status_code, 302, r.content[:500])
        line.refresh_from_db()
        self.assertEqual(line.qty_per_unit, Decimal("2.5000"))
        self.assertEqual(box.bom_lines.count(), 1)
