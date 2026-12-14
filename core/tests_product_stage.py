"""Product stage system: codes, flags, goods_type derivation, picker filters."""

import json
import re
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings

from .models import BomLine, Party, Product, ProductCategory, Unit

S = Product.Stage


def make(name, stage, **kw):
    return Product.objects.create(name=name, stage=stage, **kw)


class ProductCodeTests(TestCase):
    def test_prefix_per_stage_and_sequence(self):
        expected = {
            S.CHEMICAL: "CH", S.RAW: "RM", S.COMPOUND: "PC",
            S.BARE: "BW", S.FINISHED: "FW", S.PACKING: "PK",
        }
        for stage, prefix in expected.items():
            first = make(f"{stage} one", stage)
            second = make(f"{stage} two", stage)
            self.assertEqual(first.code, f"{prefix}-0001")
            self.assertEqual(second.code, f"{prefix}-0002")
            self.assertRegex(first.code, r"^[A-Z]{2}-\d{4}$")

    def test_customised_products_share_stage_prefix_sequence(self):
        party = Party.objects.create(name="ACME", party_type=Party.Type.CUSTOMER)
        std = make("Std rod", S.RAW)
        cust = make(
            "Custom rod", S.RAW,
            product_type=Product.ProductType.CUSTOMISED, party=party,
        )
        self.assertEqual(std.code, "RM-0001")
        self.assertEqual(cust.code, "RM-0002")
        self.assertEqual(cust.party_id, party.pk)

    def test_code_immutable_after_create(self):
        p = make("Rod", S.RAW)
        code = p.code
        p.stage = S.BARE
        p.name = "Renamed"
        p.save()
        p.refresh_from_db()
        self.assertEqual(p.code, code)
        self.assertEqual(p.stage, S.BARE)
        p.code = "XX-9999"
        p.save()
        p.refresh_from_db()
        self.assertEqual(p.code, code)

    def test_sequence_goes_past_9999_numerically(self):
        make("Seed", S.RAW, code="ignored")
        Product.objects.filter(code="RM-0001").update(code="RM-9999")
        nxt = make("Next", S.RAW)
        self.assertEqual(nxt.code, "RM-10000")
        self.assertEqual(make("After", S.RAW).code, "RM-10001")

    def test_next_code_preview_matches_created(self):
        preview = Product.next_code(S.COMPOUND)
        self.assertEqual(make("PVC", S.COMPOUND).code, preview)


class StageDefaultsTests(TestCase):
    def flags(self, p):
        return (p.can_buy, p.can_make, p.can_sell)

    def test_flag_defaults_per_stage(self):
        want = {
            S.CHEMICAL: (True, False, False),
            S.RAW: (True, False, False),
            S.COMPOUND: (True, True, True),
            S.BARE: (True, True, True),
            S.FINISHED: (False, True, True),
            S.PACKING: (True, False, False),
        }
        for stage, flags in want.items():
            with self.subTest(stage=stage):
                self.assertEqual(self.flags(make(f"p-{stage}", stage)), flags)

    def test_explicit_flags_are_kept_on_create(self):
        p = make("Bought finished", S.FINISHED, can_buy=True, can_make=False, can_sell=True)
        self.assertEqual(self.flags(p), (True, False, True))

    def test_flags_not_reset_on_edit(self):
        p = make("Bare", S.BARE)
        p.can_sell = False
        p.can_buy = False
        p.can_make = False
        p.save()
        p.refresh_from_db()
        self.assertEqual(self.flags(p), (False, False, False))

    def test_goods_type_derived_from_stage(self):
        raw = {S.CHEMICAL, S.RAW, S.PACKING}
        for stage in S.values:
            with self.subTest(stage=stage):
                p = make(f"g-{stage}", stage)
                want = (
                    Product.GoodsType.RAW_MATERIAL if stage in raw
                    else Product.GoodsType.FINISHED_GOODS
                )
                self.assertEqual(p.goods_type, want)
                self.assertEqual(p.effective_goods_type(), want)

    def test_goods_type_overwritten_when_stage_set(self):
        p = Product.objects.create(
            name="Conflict", stage=S.RAW, goods_type=Product.GoodsType.FINISHED_GOODS,
        )
        self.assertEqual(p.goods_type, Product.GoodsType.RAW_MATERIAL)

    def test_goods_type_q_still_filters_by_stage_derived_value(self):
        rod = make("Rod", S.RAW)
        wire = make("Wire", S.FINISHED)
        raw_qs = Product.objects.filter(Product.goods_type_q(Product.GoodsType.RAW_MATERIAL))
        self.assertIn(rod, raw_qs)
        self.assertNotIn(wire, raw_qs)

    def test_legacy_goods_type_without_stage_infers_stage(self):
        raw = Product.objects.create(name="Old raw", goods_type=Product.GoodsType.RAW_MATERIAL)
        fin = Product.objects.create(name="Old fin", goods_type=Product.GoodsType.FINISHED_GOODS)
        blank = Product.objects.create(name="Old blank")
        self.assertEqual((raw.stage, raw.code), (S.RAW, "RM-0001"))
        self.assertEqual(fin.stage, S.FINISHED)
        self.assertEqual(blank.stage, S.FINISHED)
        self.assertEqual(blank.goods_type, Product.GoodsType.FINISHED_GOODS)

    def test_category_goods_type_feeds_legacy_stage(self):
        cat = ProductCategory.objects.create(
            name="Rods", code="rods", goods_type=ProductCategory.GoodsType.RAW_MATERIAL,
        )
        p = Product.objects.create(name="Cat rod", category=cat)
        self.assertEqual(p.stage, S.RAW)

    def test_spec_fields_optional_and_stored(self):
        p = make(
            "Wire", S.FINISHED, metal=Product.Metal.COPPER, size_sqmm=Decimal("1.50"),
            cores=3, coil_length_m=90, cu_kg_per_km=Decimal("13.600"),
            pack_qty=Decimal("90"), std_cost=Decimal("120.50"), min_cover_months=Decimal("2.5"),
        )
        p.refresh_from_db()
        self.assertEqual((p.cores, p.coil_length_m), (3, 90))
        self.assertEqual(p.size_sqmm, Decimal("1.50"))
        bare = make("Plain", S.RAW)
        self.assertIsNone(bare.size_sqmm)
        self.assertEqual(bare.metal, "")

    def test_customised_still_needs_party(self):
        p = Product(name="Orphan", stage=S.FINISHED, product_type=Product.ProductType.CUSTOMISED)
        with self.assertRaises(ValidationError):
            p.clean()


class MakesFromTests(TestCase):
    def test_makes_from_walks_bom_to_any_depth(self):
        kg = Unit.get_nos()
        rod = make("Rod", S.RAW, unit=kg)
        bare = make("Bare", S.BARE, unit=kg)
        chem = make("Chem", S.CHEMICAL, unit=kg)
        pvc = make("PVC", S.COMPOUND, unit=kg)
        wire = make("Wire", S.FINISHED, unit=kg)
        other = make("Other", S.RAW, unit=kg)
        BomLine.objects.create(finished_product=bare, raw_material=rod, qty_per_unit=1)
        BomLine.objects.create(finished_product=pvc, raw_material=chem, qty_per_unit=1)
        BomLine.objects.create(finished_product=wire, raw_material=bare, qty_per_unit=1)
        BomLine.objects.create(finished_product=wire, raw_material=pvc, qty_per_unit=1)
        self.assertEqual(wire.makes_from(), {bare.pk, rod.pk, pvc.pk, chem.pk})
        self.assertEqual(bare.makes_from(), {rod.pk})
        self.assertEqual(rod.makes_from(), set())
        self.assertNotIn(other.pk, wire.makes_from())


class PickerFilterTests(TestCase):
    def setUp(self):
        self.chem = make("Chem", S.CHEMICAL)
        self.rod = make("Rod", S.RAW)
        self.pvc = make("PVC", S.COMPOUND)
        self.bare = make("Bare", S.BARE)
        self.wire = make("Wire", S.FINISHED)
        self.pack = make("Reel", S.PACKING)

    def ids(self, qs):
        return {p.pk for p in qs}

    def test_stage_filter_accepts_comma_list_and_ignores_junk(self):
        qs = Product.objects.for_picker(stage="raw,bare,nonsense")
        self.assertEqual(self.ids(qs), {self.rod.pk, self.bare.pk})
        self.assertEqual(Product.objects.for_picker(stage="").count(), 6)
        self.assertEqual(Product.objects.for_picker(stage="nonsense").count(), 6)

    def test_can_sell_and_can_buy(self):
        self.assertEqual(
            self.ids(Product.objects.for_picker(can_sell=True)),
            {self.pvc.pk, self.bare.pk, self.wire.pk},
        )
        self.assertEqual(
            self.ids(Product.objects.for_picker(can_buy=True)),
            {self.chem.pk, self.rod.pk, self.pvc.pk, self.bare.pk, self.pack.pk},
        )

    def test_combined(self):
        qs = Product.objects.for_picker(stage="compound,finished", can_buy=True)
        self.assertEqual(self.ids(qs), {self.pvc.pk})

    def test_from_params(self):
        from django.http import QueryDict

        qs = Product.objects.from_params(QueryDict("stage=bare,finished&can_sell=1"))
        self.assertEqual(self.ids(qs), {self.bare.pk, self.wire.pk})
        self.assertEqual(Product.objects.from_params(QueryDict("")).count(), 6)


@override_settings(REQUIRE_OWNER_2FA=False)
class ProductViewsTests(TestCase):
    def setUp(self):
        Unit.ensure_standards()
        self.kg = Unit.objects.get(code="KG")
        self.user = User.objects.create_user("prod-owner", password="x", is_superuser=True)
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.user)
        self.rod = make("Rod", S.RAW, unit=self.kg)
        self.bare = make("Bare", S.BARE, unit=self.kg)
        self.wire = make("Wire", S.FINISHED, unit=self.kg)

    def _post(self, **over):
        data = {
            "stage": "bare", "product_type": "standard", "party": "", "category": "",
            "name": "Drawn 1.8", "unit": str(self.kg.pk), "unit_weight_kg": "",
            "metal": "copper", "size_sqmm": "", "cores": "", "coil_length_m": "",
            "cu_kg_per_km": "", "pack_qty": "", "std_cost": "", "min_cover_months": "",
            "hsn_code": "", "gst_percent": "18", "is_active": "on",
            "bom_lines-TOTAL_FORMS": "0", "bom_lines-INITIAL_FORMS": "0",
            "bom_lines-MIN_NUM_FORMS": "0", "bom_lines-MAX_NUM_FORMS": "1000",
        }
        data.update(over)
        return self.client.post("/products/new/", data)

    # ---- form
    def test_form_shows_stage_first_flags_and_spec(self):
        r = self.client.get("/products/new/")
        html = r.content.decode()
        self.assertContains(r, "Chemical (for PVC compound)")
        self.assertContains(r, "Packing material")
        self.assertContains(r, 'name="can_sell"')
        self.assertContains(r, "Copper kg/km")
        self.assertContains(r, "wire-only")
        self.assertLess(html.index('id="id_stage"'), html.index('id="id_name"'))
        self.assertNotIn('id="id_goods_type"', html)

    def test_create_requires_stage(self):
        r = self._post(stage="")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Product.objects.filter(name="Drawn 1.8").exists())

    def test_create_applies_stage_defaults_and_code(self):
        r = self._post()
        self.assertEqual(r.status_code, 302, r.content[:300])
        p = Product.objects.get(name="Drawn 1.8")
        self.assertEqual(p.code, "BW-0002")  # BW-0001 is setUp's "Bare"
        self.assertEqual((p.can_buy, p.can_make, p.can_sell), (True, True, True))
        self.assertEqual(p.goods_type, Product.GoodsType.FINISHED_GOODS)
        self.assertEqual(p.metal, "copper")

    def test_create_with_explicit_flags(self):
        r = self._post(stage="raw", name="Al rod", metal="aluminium", can_sell="on", can_buy="on")
        self.assertEqual(r.status_code, 302, r.content[:300])
        p = Product.objects.get(name="Al rod")
        self.assertEqual((p.can_buy, p.can_make, p.can_sell), (True, False, True))
        self.assertEqual(p.goods_type, Product.GoodsType.RAW_MATERIAL)

    def test_wire_specs_dropped_for_non_wire_stage(self):
        r = self._post(stage="raw", name="Rod spec", size_sqmm="1.5", cores="3", cu_kg_per_km="9")
        self.assertEqual(r.status_code, 302, r.content[:300])
        p = Product.objects.get(name="Rod spec")
        self.assertIsNone(p.size_sqmm)
        self.assertIsNone(p.cores)
        self.assertIsNone(p.cu_kg_per_km)

    def test_wire_specs_kept_for_wire_stage(self):
        r = self._post(
            stage="finished", name="Flex 2x1.5", size_sqmm="1.5", cores="2",
            coil_length_m="90", cu_kg_per_km="29.2",
        )
        self.assertEqual(r.status_code, 302, r.content[:300])
        p = Product.objects.get(name="Flex 2x1.5")
        self.assertEqual((p.size_sqmm, p.cores, p.coil_length_m), (Decimal("1.50"), 2, 90))

    def test_edit_keeps_code(self):
        code = self.bare.code
        r = self.client.get(f"/products/{self.bare.pk}/edit/?mode=view")
        self.assertContains(r, code)

    # ---- list
    def test_list_has_stage_column_and_filter(self):
        r = self.client.get("/products/")
        self.assertContains(r, "<th>Stage</th>")
        self.assertContains(r, "Bare wire (drawn)")
        self.assertContains(r, "All stages")
        r = self.client.get("/products/?stage=raw")
        names = {p.name for p in r.context["products"]}
        self.assertEqual(names, {"Rod"})
        self.assertEqual(r.context["stage_filter"], "raw")
        r = self.client.get("/products/?stage=bogus")
        self.assertEqual(r.context["stage_filter"], "")
        self.assertEqual(len(r.context["products"]), 3)

    # ---- search API
    def _search(self, qs=""):
        r = self.client.get(f"/api/products/search/?{qs}")
        self.assertEqual(r.status_code, 200)
        return {row["code"]: row for row in r.json()["products"]}

    def test_search_api_unfiltered_returns_all_active(self):
        self.assertEqual(len(self._search()), 3)

    def test_search_api_stage_filter(self):
        rows = self._search("stage=raw,finished")
        self.assertEqual(set(rows), {self.rod.code, self.wire.code})
        self.assertEqual(rows[self.rod.code]["stage"], "raw")

    def test_search_api_can_sell_and_can_buy(self):
        self.assertEqual(set(self._search("can_sell=1")), {self.bare.code, self.wire.code})
        self.assertEqual(set(self._search("can_buy=1")), {self.rod.code, self.bare.code})
        self.assertEqual(set(self._search("can_buy=1&can_sell=1")), {self.bare.code})

    def test_search_api_text_and_inactive(self):
        self.assertEqual(set(self._search("q=wire")), {self.wire.code})
        Product.objects.filter(pk=self.wire.pk).update(is_active=False)
        self.assertNotIn(self.wire.code, self._search())
        self.assertIn(self.wire.code, self._search("active=0"))

    def test_search_api_requires_login(self):
        anon = Client(HTTP_HOST="localhost")
        self.assertIn(anon.get("/api/products/search/").status_code, (401, 403))

    # ---- pickers on voucher screens
    def test_purchase_form_payload_carries_flags(self):
        r = self.client.get("/purchases/new/")
        self.assertEqual(r.status_code, 200)
        rows = {p["code"]: p for p in json.loads(r.context["products_json"])}
        self.assertTrue(rows[self.rod.code]["can_buy"])
        self.assertFalse(rows[self.wire.code]["can_buy"])
        self.assertEqual(rows[self.wire.code]["stage"], "finished")
        self.assertFalse(rows[self.wire.code]["in_doc"])
        js = (settings.BASE_DIR / "core/static/core/purchase_form.js").read_text()
        self.assertIn("p.can_buy || p.in_doc", js)

    def test_bill_form_payload_carries_flags(self):
        r = self.client.get("/bills/new/?source=blank")
        self.assertEqual(r.status_code, 200)
        rows = {p["code"]: p for p in json.loads(r.context["products_json"])}
        self.assertTrue(rows[self.wire.code]["can_sell"])
        self.assertFalse(rows[self.rod.code]["can_sell"])
        self.assertContains(r, "p.can_sell || p.in_doc")

    def test_mobile_products_accepts_stage_filter(self):
        r = self.client.get("/api/mobile/products/?stage=raw")
        self.assertEqual(r.status_code, 200)
        codes = {row["code"] for row in r.json()["products"]}
        self.assertEqual(codes, {self.rod.code})


class MigrationBackfillTests(TestCase):
    """The 0096 data step: goods_type -> stage, stage flags, PREFIX-0001 codes."""

    def test_backfill_function(self):
        import importlib

        from django.apps import apps

        mod = importlib.import_module("core.migrations.0096_product_stage_system")
        raw = Product.objects.create(name="r", stage=S.RAW)
        fin = Product.objects.create(name="f", stage=S.FINISHED)
        Product.objects.filter(pk=raw.pk).update(
            stage="", goods_type="raw_material", code="SPRO00000001",
            can_buy=False, can_make=False, can_sell=False,
        )
        Product.objects.filter(pk=fin.pk).update(
            stage="", goods_type="", code="CPRO00000001",
            can_buy=False, can_make=False, can_sell=False,
        )
        mod.backfill_stage_flags_codes(apps, None)
        raw.refresh_from_db()
        fin.refresh_from_db()
        self.assertEqual((raw.stage, raw.code, raw.can_buy, raw.can_sell), ("raw", "RM-0001", True, False))
        self.assertEqual((fin.stage, fin.code, fin.can_make, fin.can_sell), ("finished", "FW-0001", True, True))
        self.assertTrue(re.match(r"^[A-Z]{2}-\d{4}$", fin.code))
