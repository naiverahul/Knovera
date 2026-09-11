"""Seed the rate-engine categories that mirror the Orflax Excel price sheets.

Idempotent: existing categories (matched by code) are left untouched, so
edits made in the Rate Sheet designer survive re-runs.

    ./manage.py seed_rate_categories
"""

from decimal import Decimal

from django.core.management.base import BaseCommand

from core.models import PackagingType, ProductCategory, RateCardEntry, RateFormula, RateVariable

V, F = "variables", "formulas"

CATEGORIES = [
    {
        "name": "Copper Cable (EVO)",
        "code": "copper-cable-evo",
        "description": "EVO series copper wire — from ORFLAX EVO SERIES PRICE.xlsx",
        V: [
            ("strands", "Strands", None, "product", "", 1, False),
            ("total_weight", "Coil Weight", None, "product", "kg", 1, False),
            ("gauge", "Gauge", None, "product", "mm", 0.1, False),
            ("length", "Length", None, "product", "m", 100, False),
            ("copper_factor", "Copper Factor", None, "constant", "", 4.12, False),
            ("copper_rate", "Copper Rate", None, "global", "₹/kg", 965, False),
            ("pvc_rate", "PVC Rate", None, "global", "₹/kg", 130, False),
            ("labour_pct", "Labour %", None, "constant", "", 0.06, False),
            ("box_cost", "Box Cost", None, "product", "₹", 18, False),
        ],
        F: [
            ("copper_weight", "Copper Weight", "gauge^2 * copper_factor * (length/100) * strands", "kg", False, False),
            ("pvc_weight", "PVC Weight", "total_weight - copper_weight", "kg", False, False),
            ("material_cost", "Material Cost", "copper_weight*copper_rate + pvc_weight*pvc_rate", "₹", False, False),
            ("labour", "Labour", "material_cost * labour_pct", "₹", False, False),
            ("rate", "Cost (w/o GST)", "material_cost + labour + box_cost", "₹", True, False),
        ],
    },
    {
        "name": "Aluminium Cable (EVO)",
        "code": "aluminium-cable-evo",
        "description": "EVO series aluminium wire — labour per kg variant",
        V: [
            ("strands", "Strands", None, "product", "", 1, False),
            ("total_weight", "Coil Weight", None, "product", "kg", 1, False),
            ("gauge", "Gauge", None, "product", "mm", 0.5, False),
            ("length", "Length", None, "product", "m", 100, False),
            ("alu_factor", "Aluminium Factor", None, "constant", "", 1.25, False),
            ("alu_rate", "Aluminium Rate", None, "global", "₹/kg", 400, False),
            ("pvc_rate", "PVC Rate", None, "global", "₹/kg", 130, False),
            ("labour_per_kg", "Labour / kg", None, "constant", "₹/kg", 8, False),
            ("box_cost", "Box Cost", None, "product", "₹", 3, False),
        ],
        F: [
            ("alu_weight", "Aluminium Weight", "gauge^2 * alu_factor * (length/100) * strands", "kg", False, False),
            ("pvc_weight", "PVC Weight", "total_weight - alu_weight", "kg", False, False),
            ("material_cost", "Material Cost", "alu_weight*alu_rate + pvc_weight*pvc_rate", "₹", False, False),
            ("labour", "Labour", "total_weight * labour_per_kg", "₹", False, False),
            ("rate", "Cost (w/o GST)", "material_cost + labour + box_cost", "₹", True, False),
        ],
    },
    {
        "name": "PVC Compound",
        "code": "pvc-compound",
        "description": "Compound recipe cost — from PVC SHEET.xlsx (per-kg cost)",
        V: [
            ("resin_qty", "Resin Qty", None, "product", "kg", 25, False),
            ("resin_rate", "Resin Rate", None, "global", "₹/kg", 90, False),
            ("cp_qty", "C.P. Qty", None, "product", "kg", 20, False),
            ("cp_rate", "C.P. Rate", None, "global", "₹/kg", 60, False),
            ("dop_qty", "D.O.P Qty", None, "product", "kg", 0, False),
            ("dop_rate", "D.O.P Rate", None, "global", "₹/kg", 160, False),
            ("dvp_qty", "D.V.P Qty", None, "product", "kg", 0, False),
            ("dvp_rate", "D.V.P Rate", None, "global", "₹/kg", 150, False),
            ("calcium_qty", "Calcium Qty", None, "product", "kg", 0, False),
            ("calcium_rate", "Calcium Rate", None, "global", "₹/kg", 20, False),
            ("onepack_qty", "One Pack Qty", None, "product", "kg", 0, False),
            ("onepack_rate", "One Pack Rate", None, "global", "₹/kg", 125, False),
            ("labour_per_kg", "Labour / kg", None, "product", "₹/kg", 3.5, False),
        ],
        F: [
            ("total_qty", "Batch Qty",
             "resin_qty + cp_qty + dop_qty + dvp_qty + calcium_qty + onepack_qty", "kg", False, False),
            ("total_cost", "Batch Cost",
             "resin_qty*resin_rate + cp_qty*cp_rate + dop_qty*dop_rate + dvp_qty*dvp_rate"
             " + calcium_qty*calcium_rate + onepack_qty*onepack_rate", "₹", False, False),
            ("rate", "Cost / kg", "total_cost / total_qty + labour_per_kg", "₹/kg", True, False),
        ],
    },
    {
        "name": "Copper Charak (Job)",
        "code": "copper-charak",
        "description": "Rod drawing job — net weight after packing, rate = rod + drawing",
        V: [
            ("gross_weight", "Gross Weight", None, "line", "kg", 0, False),
            ("reels_sr", "White packing", None, "line", "nos", 0, False),
            ("reels_br", "Black packing", None, "line", "nos", 0, False),
            ("reel_sr_wt", "White packing weight", None, "constant", "kg", 0.150, False),
            ("reel_br_wt", "Black packing weight", None, "constant", "kg", 0.190, False),
            ("rod_rate", "Rod Rate", None, "global", "₹/kg", 1382, True),
            ("drawing", "Drawing Cost", None, "product", "₹/kg", 28, True),
        ],
        F: [
            ("reels_weight", "Packing weight", "reels_sr*reel_sr_wt + reels_br*reel_br_wt", "kg", False, False),
            ("net_weight", "Net Weight", "gross_weight - reels_weight", "kg", False, True),
            ("rate", "Rate / kg", "rod_rate + drawing", "₹/kg", True, False),
        ],
    },
]


class Command(BaseCommand):
    help = "Seed rate-engine product categories mirroring the Excel price sheets (idempotent)."

    def handle(self, *args, **options):
        created = 0
        for spec in CATEGORIES:
            if ProductCategory.objects.filter(code=spec["code"]).exists():
                self.stdout.write(f"= {spec['name']} (exists, untouched)")
                continue
            cat = ProductCategory.objects.create(
                name=spec["name"], code=spec["code"], description=spec["description"],
            )
            PackagingType.ensure_defaults()
            pack_by_code = {
                t.rate_qty_code: t for t in PackagingType.objects.filter(is_active=True) if t.rate_qty_code
            }
            pack_by_code.update({
                "reels_sr": PackagingType.objects.filter(code="white").first(),
                "reels_br": PackagingType.objects.filter(code="black").first(),
            })
            for i, row in enumerate(spec[V]):
                code, name, _legacy, scope, unit, default, show = row
                RateVariable.objects.create(
                    category=cat, code=code, name=name, scope=scope, unit=unit,
                    default_value=Decimal(str(default)), show_on_bill=False, sort_order=i,
                    packaging_type=pack_by_code.get(code),
                )
                if scope == "global":
                    RateCardEntry.objects.get_or_create(
                        code=code,
                        defaults={"name": name, "unit": unit, "value": Decimal(str(default))},
                    )
            for i, row in enumerate(spec[F]):
                code, name, expression, unit, is_rate, is_qty = row
                RateFormula.objects.create(
                    category=cat, code=code, name=name, expression=expression, unit=unit,
                    is_rate=is_rate, is_qty=is_qty, show_on_bill=False, sort_order=i,
                )
            created += 1
            from core.returnable import sync_category_packing_from_variables
            sync_category_packing_from_variables(cat)
            self.stdout.write(self.style.SUCCESS(f"+ {spec['name']}"))
        self.stdout.write(f"Done. {created} categories created.")
