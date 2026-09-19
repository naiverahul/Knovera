"""Load local dummy copper + returnable packing data so the screens have something to show.

Idempotent. Re-run with --reset to wipe the previous DEMO-REELS slips/returns/opening.

    ./.venv/bin/python manage.py seed_demo_reels
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    Dispatch,
    DispatchLine,
    DispatchPackingLine,
    EmptyReturn,
    EmptyReturnLine,
    PackingMaterial,
    PackingTransaction,
    Party,
    Product,
    ProductCategory,
    RateFormula,
    RateVariable,
    StockLedger,
    Unit,
)

MARKER = "DEMO-REELS"

FINISHED_VARS = [
    ("gross_weight", "Gross weight", "line", "kg"),
    ("no_of_reels", "No of white packing", "line", "nos"),
    ("no_of_black_reels", "No of black packing", "line", "nos"),
    ("reel_weight_white", "White packing weight", "constant", "kg"),
    ("reel_weight_black", "Black packing weight", "constant", "kg"),
    ("rod_rate", "Rod rate", "product", "₹/kg"),
    ("drawing", "Drawing", "product", "₹/kg"),
]
FINISHED_FORMS = [
    (
        "net_weight", "Net weight",
        "gross_weight - ((reel_weight_white*no_of_reels)+(no_of_black_reels*reel_weight_black))",
        True, False,
    ),
    ("net_price", "Net price", "rod_rate+drawing", False, True),
]
CHARAK_VARS = [
    ("gross_wt", "Gross WT.", "line", "kg"),
    ("charak_wt", "Charak WT", "line", "kg"),
    ("no_of_charak", "No of Charak packing", "line", "nos"),
    ("rod_rate", "Rod Rate", "product", "₹/kg"),
    ("drawing", "Drawing", "product", "₹/kg"),
]
CHARAK_FORMS = [
    ("net_weight", "Net weight", "gross_wt-charak_wt", True, False),
    ("net_rate", "Net rate", "rod_rate+drawing", False, True),
]


def _qty(n) -> Decimal:
    return Decimal(str(n))


class Command(BaseCommand):
    help = "Dummy copper SKUs + packing movements for the local demo database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true",
            help="Delete previous DEMO-REELS slips/returns/opening, then reseed.",
        )

    def handle(self, *args, **options):
        with transaction.atomic():
            if options["reset"]:
                self._reset()
            elif PackingTransaction.objects.filter(note__startswith=MARKER).exists():
                self.stdout.write("DEMO-REELS already loaded. Use --reset to rebuild.")
                return
            self._seed()
        self.stdout.write(self.style.SUCCESS("Demo packing loaded."))

    def _reset(self):
        led = PackingTransaction.objects.filter(note__startswith=MARKER)
        slip_ids = list(led.exclude(dispatch_id=None).values_list("dispatch_id", flat=True).distinct())
        er_ids = list(led.exclude(empty_return_id=None).values_list("empty_return_id", flat=True).distinct())
        led.delete()
        EmptyReturn.objects.filter(pk__in=er_ids).delete()
        for slip in Dispatch.objects.filter(pk__in=slip_ids):
            StockLedger.objects.filter(dispatch=slip).delete()
            slip.lines.all().delete()
            slip.delete()
        self.stdout.write("Cleared previous DEMO-REELS rows.")

    def _seed(self):
        Unit.ensure_standards()
        PackingMaterial.ensure_defaults()
        kg = Unit.objects.get(code="KG")
        user = User.objects.filter(is_superuser=True).first()

        raw_cat = self._category(
            "Copper", "copper", ProductCategory.GoodsType.RAW_MATERIAL, "Raw rod — no packing",
        )
        fin_cat = self._category(
            "Copper Finished", "copper-finished",
            ProductCategory.GoodsType.FINISHED_GOODS, "Drawn wire on White/Black packing",
        )
        chk_cat = self._category(
            "Copper Charak Finished", "copper-charak-finished",
            ProductCategory.GoodsType.FINISHED_GOODS, "Charak — larger packing",
        )
        self._sheet(fin_cat, FINISHED_VARS, FINISHED_FORMS, {
            "reel_weight_white": "0.130", "reel_weight_black": "0.190",
            "rod_rate": "1440", "drawing": "28",
        })
        self._sheet(chk_cat, CHARAK_VARS, CHARAK_FORMS, {
            "rod_rate": "1440", "drawing": "30",
        })

        rod = self._product("Copper 16 No.", raw_cat, kg)
        p232 = self._product("Copper 232", fin_cat, kg)
        p223 = self._product("Copper 223/8.8", fin_cat, kg)
        p195 = self._product("Copper 195/7.7", fin_cat, kg)
        p011 = self._product("Copper 011", fin_cat, kg)
        p248 = self._product("Copper 248", fin_cat, kg)
        p232c = self._product("Copper 232 Charak", chk_cat, kg)
        p248c = self._product("Copper 248 Charak", chk_cat, kg)

        sharma = Party.objects.filter(name="Sharma Traders").first()
        if sharma is None:
            sharma = Party.objects.create(
                name="Sharma Traders", party_type=Party.Type.CUSTOMER,
                gstin="27ABCDE1234F1Z5", city="Pune",
                address_line1="MIDC, Bhosari",
            )
        mehta = Party.objects.filter(name="Mehta Wire Works").first()
        if mehta is None:
            mehta = Party.objects.create(
                name="Mehta Wire Works", party_type=Party.Type.CUSTOMER,
                gstin="24MEHTA1234F1Z5", city="Ahmedabad",
                address_line1="Naroda GIDC",
            )
        gupta = Party.objects.filter(name="Gupta Cables").first()
        if gupta is None:
            gupta = Party.objects.create(
                name="Gupta Cables", party_type=Party.Type.CUSTOMER,
                gstin="09GUPTA1234F1Z8", city="Noida",
                address_line1="Sector 63",
            )

        types = {t.code: t for t in PackingMaterial.objects.all()}
        self._opening(types["white"], 800, user)
        self._opening(types["black"], 400, user)
        self._opening(types["charak"], 40, user)

        self._slip(sharma, user, [
            (p232, "215.300", {"white": "43"}),
            (p223, "191.700", {"white": "38"}),
            (p223, "307.220", {"black": "58"}),
        ], "W/B mixed sizes — paper stock sheet")
        self._slip(mehta, user, [
            (p195, "571.550", {"white": "142"}),
            (p248c, "250.000", {"charak": "3"}),
        ], "White + Charak")
        self._slip(gupta, user, [
            (p011, "997.900", {"white": "223"}),
            (p011, "15.250", {"black": "3"}),
            (p248, "139.750", {"white": "29"}),
        ], "011 on both packing colours")

        er = EmptyReturn.objects.create(
            party=sharma, notes="Returned with truck", created_by=user,
        )
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=types["white"],
            qty=_qty(20), actual_weight_kg=_qty(20),
        )
        EmptyReturnLine.objects.create(
            empty_return=er, packaging_type=types["black"],
            qty=_qty(10), actual_weight_kg=_qty(10),
        )
        er.post(user=user)
        PackingTransaction.objects.filter(empty_return=er).update(note=f"{MARKER} return {er.slip_no}")

        unused = rod  # keep raw SKU in the catalog even if this run never consumes it
        self.stdout.write(f"Raw SKU {unused.code}; 3 gated slips + 1 empty return.")

    def _category(self, name, code, goods_type, description):
        cat = ProductCategory.objects.filter(code=code).first()
        if cat is None:
            cat = ProductCategory.objects.filter(name=name).first()
        if cat is None:
            return ProductCategory.objects.create(
                name=name, code=code, goods_type=goods_type, description=description,
            )
        cat.code = code or cat.code
        cat.goods_type = goods_type or cat.goods_type
        if description and not cat.description:
            cat.description = description
        cat.save()
        return cat

    def _sheet(self, cat, variables, formulas, defaults):
        types = {t.code: t for t in PackingMaterial.objects.all()}
        pack_by_code = {
            "no_of_reels": types.get("white"),
            "no_of_black_reels": types.get("black"),
            "no_of_charak": types.get("charak"),
        }
        for i, (code, name, scope, unit) in enumerate(variables):
            obj, _ = RateVariable.objects.get_or_create(
                category=cat, code=code,
                defaults={
                    "name": name, "scope": scope, "unit": unit,
                    "default_value": _qty(defaults.get(code, "0")), "sort_order": i,
                },
            )
            ptype = pack_by_code.get(code)
            if ptype and obj.packaging_type_id != ptype.pk:
                obj.packaging_type = ptype
                obj.save(update_fields=["packaging_type"])
        for i, (code, name, expr, is_qty, is_rate) in enumerate(formulas):
            RateFormula.objects.get_or_create(
                category=cat, code=code,
                defaults={
                    "name": name, "expression": expr, "unit": "kg" if is_qty else "₹/kg",
                    "is_qty": is_qty, "is_rate": is_rate, "sort_order": i,
                },
            )

    def _product(self, name, category, unit):
        obj = Product.objects.filter(name=name).first()
        if obj:
            if obj.category_id != category.pk or obj.unit_id != unit.pk:
                obj.category = category
                obj.unit = unit
                obj.save()
            return obj
        return Product.objects.create(name=name, category=category, unit=unit)

    def _opening(self, ptype, qty, user):
        if PackingTransaction.objects.filter(
            packing_material=ptype,
            transaction_type=PackingTransaction.TransactionType.OPENING,
            note=f"{MARKER} opening",
        ).exists():
            return
        PackingTransaction.objects.create(
            packing_material=ptype, party=None,
            quantity=_qty(qty), actual_weight_kg=_qty(qty),
            transaction_type=PackingTransaction.TransactionType.OPENING,
            created_by=user, note=f"{MARKER} opening",
        )

    def _slip(self, party, user, lines, hint):
        slip = Dispatch(
            party=party, transport_name="Self", vehicle_number="MH12AB1234",
            notes=hint, created_by=user,
        )
        slip.save()
        types = {t.code: t for t in PackingMaterial.objects.all()}
        for product, kg, packing in lines:
            dline = DispatchLine.objects.create(
                dispatch=slip, product=product, units=_qty(kg),
                weight_kg=_qty(kg),
            )
            for code, qty in (packing or {}).items():
                ptype = types.get(code)
                n = _qty(qty)
                if ptype is None or n <= 0:
                    continue
                DispatchPackingLine.objects.create(
                    dispatch_line=dline, packing_material=ptype,
                    qty=n, actual_weight_kg=n,
                )
        slip.gate_scan(user=user)
        PackingTransaction.objects.filter(dispatch=slip).update(note=f"{MARKER} issue {slip.slip_no}")
        self.stdout.write(f"  {slip.slip_no} → {party.name}")
        return slip
