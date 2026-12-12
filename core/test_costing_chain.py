"""Multi-stage cost roll-up: chemicals -> PVC compound -> insulated wire."""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from . import costing
from .models import BomLine, Product, ProductCategory, RawMaterialPrice, Unit


def _product(name, unit, goods):
    return Product.objects.create(
        name=name, product_type=Product.ProductType.STANDARD, unit=unit, goods_type=goods,
    )


class MultiStageCostTests(TestCase):
    def setUp(self):
        kg = Unit.objects.get(code="KG")
        raw, fin = ProductCategory.GoodsType.RAW_MATERIAL, ProductCategory.GoodsType.FINISHED_GOODS
        self.pvc_resin = _product("PVC resin", kg, raw)
        self.dop = _product("DOP plasticiser", kg, raw)
        self.rod = _product("Copper rod", kg, raw)
        self.compound = _product("PVC compound", kg, fin)
        self.bare = _product("Bare copper wire", kg, fin)
        self.wire = _product("PVC wire coil", kg, fin)
        today = timezone.localdate()
        for p, rate in ((self.pvc_resin, "80"), (self.dop, "120"), (self.rod, "800")):
            RawMaterialPrice.objects.create(
                product=p, effective_from=today, qty=Decimal("100"), rate=Decimal(rate),
            )
        # compound: 0.7 kg resin + 0.3 kg DOP per kg = 56 + 36 = 92 / kg
        BomLine.objects.create(finished_product=self.compound, raw_material=self.pvc_resin, qty_per_unit="0.7")
        BomLine.objects.create(finished_product=self.compound, raw_material=self.dop, qty_per_unit="0.3")
        # bare wire: 1.02 kg rod per kg (2% drawing loss) = 816
        BomLine.objects.create(finished_product=self.bare, raw_material=self.rod, qty_per_unit="1.02")
        # wire: 0.8 kg bare + 0.25 kg compound = 652.8 + 23 = 675.8 / kg
        BomLine.objects.create(finished_product=self.wire, raw_material=self.bare, qty_per_unit="0.8")
        BomLine.objects.create(finished_product=self.wire, raw_material=self.compound, qty_per_unit="0.25")

    def test_single_level_unchanged(self):
        self.assertEqual(costing.bom_unit_cost(self.compound), Decimal("92.0000"))
        self.assertEqual(costing.bom_unit_cost(self.bare), Decimal("816.0000"))

    def test_chain_rolls_up_through_in_house_components(self):
        self.assertEqual(costing.bom_unit_cost(self.wire), Decimal("675.8000"))

    def test_bulk_map_matches_single(self):
        ids = [self.compound.pk, self.bare.pk, self.wire.pk]
        bulk = costing.bom_unit_cost_map(ids)
        for p in (self.compound, self.bare, self.wire):
            self.assertEqual(bulk[p.pk], costing.bom_unit_cost(p))

    def test_purchase_price_wins_over_bom_for_a_component(self):
        # compound also bought in at 100 -> wire uses 100, not the 92 recipe cost
        RawMaterialPrice.objects.create(
            product=self.compound, effective_from=timezone.localdate(),
            qty=Decimal("10"), rate=Decimal("100"),
        )
        self.assertEqual(costing.bom_unit_cost(self.wire), Decimal("677.8000"))
        self.assertEqual(costing.bom_unit_cost_map([self.wire.pk])[self.wire.pk], Decimal("677.8000"))

    def test_cycle_does_not_hang(self):
        BomLine.objects.create(finished_product=self.dop, raw_material=self.compound, qty_per_unit="1")
        RawMaterialPrice.objects.filter(product=self.dop).delete()
        costing.bom_unit_cost(self.compound)
        costing.bom_unit_cost_map([self.compound.pk])
