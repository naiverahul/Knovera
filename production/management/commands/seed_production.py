"""Dummy stage-wise production data: machines, workers, scrap reasons, conversion
costs and about two weeks of runs. Builds on the demo chain from ``seed_orflax_chain``.
Safe to re-run: runs are only created when there are none."""

import random
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import BomLine, EntryMode, Product, StockLedger, Unit, stamp_created_at
from core.stock import StockQty

from production.models import (
    CostSetting, Machine, ProductionRun, ScrapReason, Worker,
)

MACHINES = [
    ("CMP-1", "PVC compounder 1", "compound"), ("CMP-2", "PVC compounder 2", "compound"),
    ("DRW-1", "Drawing line 1", "drawing"), ("DRW-2", "Drawing line 2", "drawing"),
    ("DRW-3", "Drawing line 3", "drawing"),
    ("EXT-1", "Extruder 1", "extrusion"), ("EXT-2", "Extruder 2", "extrusion"),
    ("EXT-3", "Extruder 3", "extrusion"),
    ("CLG-1", "Coiling machine 1", "coiling"), ("CLG-2", "Coiling machine 2", "coiling"),
]
WORKERS = [
    "Ramesh Kumar", "Suresh Yadav", "Mahesh Singh", "Dinesh Patel", "Rajesh Verma",
    "Anil Sharma", "Vijay Gupta", "Sunil Mishra", "Manoj Tiwari", "Deepak Chauhan",
]
SCRAP = ["Die change", "Start-up waste", "Sparking / pinholes", "Wrong size", "Breakage", "Colour change"]
CONVERSION = {"compound": "6.00", "drawing": "24.00", "extrusion": "18.00", "coiling": "4.00"}
DAYS = 14


class Command(BaseCommand):
    help = "Seed machines, workers, scrap reasons, cost settings and ~2 weeks of production runs."

    @transaction.atomic
    def handle(self, *args, **opts):
        call_command("seed_orflax_chain", verbosity=0)
        rng = random.Random(42)
        kg = Unit.objects.get(code="KG")

        for code, name, stage in MACHINES:
            Machine.objects.get_or_create(code=code, defaults={"name": name, "stage": stage})
        for name in WORKERS:
            Worker.objects.get_or_create(name=name)
        for name in SCRAP:
            ScrapReason.objects.get_or_create(name=name)
        for stage, rate in CONVERSION.items():
            CostSetting.objects.update_or_create(stage=stage, defaults={"conversion_per_kg": Decimal(rate)})

        compound = Product.objects.get(name="PVC Compound (demo recipe)")
        bare = Product.objects.get(name="Bare copper wire (drawn)")
        wire = Product.objects.get(name="PVC copper wire 1.5 sq.mm (per kg)")
        wrap, _ = Product.objects.get_or_create(
            name="Coil packing wrap", defaults={"unit": kg, "stage": Product.Stage.PACKING})
        coil, _ = Product.objects.get_or_create(
            name="PVC copper wire 1.5 sq.mm coil (90 m)",
            defaults={"unit": kg, "stage": Product.Stage.FINISHED, "coil_length_m": 90})
        BomLine.objects.get_or_create(finished_product=coil, raw_material=wire, defaults={"qty_per_unit": Decimal("1.0000")})
        BomLine.objects.get_or_create(finished_product=coil, raw_material=wrap, defaults={"qty_per_unit": Decimal("0.0100")})

        if ProductionRun.objects.exists():
            self.stdout.write("Production runs already exist; masters topped up, no runs added.")
            return

        user = get_user_model().objects.filter(is_superuser=True).first()
        today = timezone.localdate()
        start = today - timedelta(days=DAYS)
        self._opening_stock(start - timedelta(days=1), user, [
            (p, Decimal("60000")) for p in Product.objects.filter(stage__in=["chemical", "raw"])
        ] + [(wrap, Decimal("2000"))])

        compounders = list(Machine.objects.filter(stage="compound", is_active=True))
        drawers = list(Machine.objects.filter(stage="drawing", is_active=True))
        extruders = list(Machine.objects.filter(stage="extrusion", is_active=True))
        coilers = list(Machine.objects.filter(stage="coiling", is_active=True))
        workers = list(Worker.objects.all())
        reasons = list(ScrapReason.objects.all())

        def run(stage, product, machines, day, qty, shift):
            scrap = (qty * Decimal(rng.randint(5, 40)) / 1000).quantize(Decimal("0.001"))
            return ProductionRun.record(
                stage=stage, product=product, machine=rng.choice(machines), work_date=day, shift=shift,
                operator=rng.choice(workers), helper=rng.choice(workers + [None]),
                qty_out=qty, scrap_qty=scrap, scrap_reason=rng.choice(reasons) if scrap else None,
                remarks="Seeded", user=user,
            )

        count = 0
        for n in range(DAYS):
            day = start + timedelta(days=n)
            if day.weekday() == 6:  # Sunday off
                continue
            for shift in ("day", "night"):
                run("compound", compound, compounders, day, Decimal(rng.randint(250, 450)), shift)
                run("drawing", bare, drawers, day, Decimal(rng.randint(700, 1000)), shift)
                run("extrusion", wire, extruders, day, Decimal(rng.randint(500, 800)), shift)
                count += 3
            run("coiling", coil, coilers, day, Decimal(rng.randint(300, 600)), "day")
            count += 1
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {len(MACHINES)} machines, {len(WORKERS)} workers, {count} runs ({DAYS} days)."))

    @staticmethod
    def _opening_stock(day, user, items):
        rows = []
        for product, qty in items:
            du, dk = StockQty.to_deltas(product, qty)
            rows.append(StockLedger.objects.create(
                product=product, delta_units=du, delta_kg=dk, reason=StockLedger.Reason.ADJUSTMENT,
                entry_mode=EntryMode.MANUAL, note="Seed opening stock", created_by=user,
            ).pk)
        stamp_created_at(rows, day)
