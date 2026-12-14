"""Demo three-stage chain: chemicals -> PVC compound -> bare copper -> PVC wire.

Quantities and prices are DEMO values to show the cost roll-up. The real
20-25 chemical recipe and rates come from the factory. Safe to re-run.
"""
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import BomLine, Product, RawMaterialPrice, Unit

# name, rate Rs/kg, kg per 1 kg of PVC compound
CHEMICALS = [
    ("PVC resin (SG-5)", "82", "0.5600"),
    ("DOP plasticiser", "118", "0.2800"),
    ("Calcium carbonate filler", "14", "0.0900"),
    ("Tribasic lead stabiliser", "210", "0.0300"),
    ("Stearic acid lubricant", "135", "0.0030"),
    ("Titanium dioxide", "260", "0.0020"),
    ("Colour masterbatch", "320", "0.0010"),
    ("Epoxidised soyabean oil", "150", "0.0040"),
]


class Command(BaseCommand):
    help = "Create the demo PVC compound / bare wire / PVC wire chain with BOMs and prices."

    @transaction.atomic
    def handle(self, *args, **opts):
        kg = Unit.objects.get(code="KG")

        def prod(name, stage):
            p, _ = Product.objects.get_or_create(
                name=name,
                defaults={"product_type": Product.ProductType.STANDARD, "unit": kg, "stage": stage},
            )
            return p

        def price(p, rate):
            if not p.price_history.exists():
                RawMaterialPrice.objects.create(
                    product=p, effective_from=date.today(), qty=Decimal("1000"),
                    rate=Decimal(rate), source=RawMaterialPrice.Source.OPENING,
                )

        def bom(parent, child, qty):
            BomLine.objects.get_or_create(
                finished_product=parent, raw_material=child, defaults={"qty_per_unit": Decimal(qty)},
            )

        compound = prod("PVC Compound (demo recipe)", Product.Stage.COMPOUND)
        for name, rate, qty in CHEMICALS:
            chem = prod(name, Product.Stage.CHEMICAL)
            price(chem, rate)
            bom(compound, chem, qty)

        rod = prod("Copper rod 8mm", Product.Stage.RAW)
        price(rod, "845")
        bare = prod("Bare copper wire (drawn)", Product.Stage.BARE)
        bom(bare, rod, "1.0200")  # 2% drawing loss

        wire = prod("PVC copper wire 1.5 sq.mm (per kg)", Product.Stage.FINISHED)
        bom(wire, bare, "0.7200")
        bom(wire, compound, "0.2800")
        self.stdout.write(self.style.SUCCESS("Chain ready: compound, bare wire, PVC wire."))
