"""Stage-wise production: compound -> drawing -> extrusion -> coiling.

Every run posts its output IN and its inputs OUT on ``core.StockLedger``
(the same ledger ``core.ProductionEntry`` uses, so ``Product.cached_stock``
stays right through the ledger signals). Rows are linked back to the run
through ``out_ledger`` / ``ProductionInput.ledger`` because core's ledger has
no FK for this app. Like ProductionEntry, a run never blocks on low stock:
negative stock is allowed and shows in the Negative Stock report.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from core.models import EntryMode, Product, StockLedger, stamp_created_at
from core.stock import StockQty

ZERO = Decimal("0")
Q3 = Decimal("0.001")

# key: (label, product stage made, machine stage, lot letter)
STAGES = {
    "compound": ("PVC Compound", "compound", "compound", "C"),
    "drawing": ("Copper Drawing", "bare", "drawing", "D"),
    "extrusion": ("Extrusion", "finished", "extrusion", "E"),
    "coiling": ("Coiling / Packing", "finished", "coiling", "K"),
}
STAGE_CHOICES = [(k, v[0]) for k, v in STAGES.items()]
# Product stage -> production stage that makes it (planning). Coiling is never auto-planned.
PLAN_STAGE_FOR_PRODUCT = {"finished": "extrusion", "bare": "drawing", "compound": "compound"}


def stage_product_stage(stage: str) -> str:
    return STAGES[stage][1]


class Machine(models.Model):
    code = models.CharField(max_length=12, unique=True)
    name = models.CharField(max_length=80)
    stage = models.CharField(max_length=10, choices=STAGE_CHOICES)
    notes = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["stage", "code"]

    def __str__(self):
        return f"{self.code} {self.name}"


class Worker(models.Model):
    """A person on the factory floor (operator / helper)."""

    name = models.CharField(max_length=80)
    phone = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ScrapReason(models.Model):
    name = models.CharField(max_length=60, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ProductionRun(models.Model):
    class Shift(models.TextChoices):
        DAY = "day", "Day"
        NIGHT = "night", "Night"

    stage = models.CharField(max_length=10, choices=STAGE_CHOICES)
    lot_no = models.CharField(max_length=24, unique=True, editable=False)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="production_runs")
    machine = models.ForeignKey(Machine, on_delete=models.PROTECT, related_name="runs")
    work_date = models.DateField(default=timezone.localdate)
    shift = models.CharField(max_length=6, choices=Shift.choices, default=Shift.DAY)
    operator = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="runs_operated")
    helper = models.ForeignKey(
        Worker, null=True, blank=True, on_delete=models.PROTECT, related_name="runs_helped",
    )
    qty_out = models.DecimalField(
        "Good output", max_digits=12, decimal_places=3, validators=[MinValueValidator(Q3)],
    )
    scrap_qty = models.DecimalField(
        "Scrap / wastage", max_digits=12, decimal_places=3, default=ZERO,
        validators=[MinValueValidator(ZERO)],
    )
    scrap_reason = models.ForeignKey(
        ScrapReason, null=True, blank=True, on_delete=models.SET_NULL, related_name="runs",
    )
    remarks = models.CharField(max_length=200, blank=True)
    out_ledger = models.OneToOneField(
        StockLedger, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-work_date", "-id"]
        indexes = [models.Index(fields=["work_date"], name="prodrun_date")]

    def __str__(self):
        return self.lot_no

    @property
    def stage_label(self) -> str:
        return STAGES[self.stage][0]

    @property
    def yield_pct(self):
        total = self.qty_out + self.scrap_qty
        return round(100 * self.qty_out / total, 1) if total else None

    # ---- lot numbers
    @staticmethod
    def next_lot(stage, day):
        """C/D/E/K + yymmdd + '-' + 3-digit serial for that stage and day."""
        prefix = f"{STAGES[stage][3]}{day:%y%m%d}-"
        last = (
            ProductionRun.objects.select_for_update().filter(lot_no__startswith=prefix)
            .order_by("-lot_no").values_list("lot_no", flat=True).first()
        )
        n = int(last.split("-")[1]) + 1 if last else 1
        return f"{prefix}{n:03d}"

    # ---- inputs
    @staticmethod
    def suggest_inputs(product, made):
        """[(component, qty)] = BOM qty per unit x ``made`` (output + scrap), in the component's unit."""
        out = []
        for line in product.bom_lines.select_related("raw_material", "raw_material__unit"):
            qty = (line.qty_per_unit * Decimal(made)).quantize(Q3)
            if qty > 0:
                out.append((line.raw_material, qty))
        return out

    # ---- stock
    def _ledger(self, product, qty, reason, note):
        du, dk = StockQty.to_deltas(product, qty)
        return StockLedger.objects.create(
            product=product, delta_units=du, delta_kg=dk, reason=reason,
            entry_mode=EntryMode.MANUAL, note=note[:200], created_by=self.created_by,
        )

    def post_stock(self):
        """Output IN, every input OUT. Caller holds the transaction."""
        rows = []
        out = self._ledger(
            self.product, self.qty_out, StockLedger.Reason.PRODUCTION,
            f"{self.stage_label} {self.lot_no}",
        )
        rows.append(out.pk)
        type(self).objects.filter(pk=self.pk).update(out_ledger=out)
        self.out_ledger = out
        for line in self.inputs.select_related("product", "product__unit"):
            row = self._ledger(
                line.product, -line.qty, StockLedger.Reason.RAW_CONSUMPTION,
                f"Used for {self.product.name} {self.lot_no}",
            )
            ProductionInput.objects.filter(pk=line.pk).update(ledger=row)
            rows.append(row.pk)
        stamp_created_at(rows, self.work_date)

    def reverse_stock(self):
        """Delete this run's ledger rows (signals fix ``cached_stock``). Nothing written in their place."""
        ids = [i for i in self.inputs.values_list("ledger_id", flat=True) if i]
        if self.out_ledger_id:
            ids.append(self.out_ledger_id)
        if ids:
            for row in StockLedger.objects.filter(pk__in=ids).select_related("product", "product__unit"):
                row.delete()
        self.inputs.update(ledger=None)
        type(self).objects.filter(pk=self.pk).update(out_ledger=None)
        self.out_ledger = None

    # ---- create / edit / delete
    @classmethod
    @transaction.atomic
    def record(
        cls, *, stage, product, machine, work_date, shift, operator, helper=None, qty_out,
        scrap_qty=ZERO, scrap_reason=None, remarks="", user=None, inputs=None,
    ):
        """Save a run and move stock. ``inputs`` = [(product, qty)]; None = BOM x (out + scrap)."""
        scrap_qty = scrap_qty or ZERO
        run = cls.objects.create(
            stage=stage, lot_no=cls.next_lot(stage, work_date), product=product, machine=machine,
            work_date=work_date, shift=shift, operator=operator, helper=helper,
            qty_out=qty_out, scrap_qty=scrap_qty, scrap_reason=scrap_reason,
            remarks=remarks, created_by=user,
        )
        run._replace_inputs(inputs, qty_out + scrap_qty)
        run.post_stock()
        return run

    @transaction.atomic
    def revise(
        self, *, product, machine, work_date, shift, operator, helper=None, qty_out,
        scrap_qty=ZERO, scrap_reason=None, remarks="", inputs=None,
    ):
        """Edit a run: take its old stock back, update, post the new stock."""
        self.reverse_stock()
        if work_date != self.work_date:
            self.work_date = work_date
            self.lot_no = self.next_lot(self.stage, work_date)
        scrap_qty = scrap_qty or ZERO
        self.product, self.machine, self.shift = product, machine, shift
        self.operator, self.helper = operator, helper
        self.qty_out, self.scrap_qty, self.scrap_reason = qty_out, scrap_qty, scrap_reason
        self.remarks = remarks
        self.save()
        self._replace_inputs(inputs, qty_out + scrap_qty)
        self.post_stock()
        return self

    def _replace_inputs(self, inputs, made):
        self.inputs.all().delete()
        if inputs is None:
            inputs = self.suggest_inputs(self.product, made)
        for comp, qty in inputs:
            qty = Decimal(qty)
            if qty > 0:
                ProductionInput.objects.create(run=self, product=comp, qty=qty)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        self.reverse_stock()
        return super().delete(*args, **kwargs)


class ProductionInput(models.Model):
    """Material used by a run. Suggested from the BOM, editable."""

    run = models.ForeignKey(ProductionRun, on_delete=models.CASCADE, related_name="inputs")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    qty = models.DecimalField(
        max_digits=14, decimal_places=3, validators=[MinValueValidator(Q3)],
    )
    ledger = models.OneToOneField(
        StockLedger, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.product.code} x {self.qty}"


class ProductionPlan(models.Model):
    """The day's plan: suggested from shortages, edited, then published."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    day = models.DateField(unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-day"]

    def __str__(self):
        return f"Plan {self.day:%d-%m-%Y}"


class PlanLine(models.Model):
    plan = models.ForeignKey(ProductionPlan, on_delete=models.CASCADE, related_name="lines")
    machine = models.ForeignKey(Machine, on_delete=models.PROTECT, related_name="plan_lines")
    shift = models.CharField(max_length=6, choices=ProductionRun.Shift.choices, default="day")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="plan_lines")
    qty = models.DecimalField(max_digits=12, decimal_places=3, validators=[MinValueValidator(Q3)])
    reason = models.CharField(max_length=120, blank=True, help_text="Why: booking shortage, minimum stock...")

    class Meta:
        ordering = ["machine__code", "shift", "id"]

    @property
    def done(self):
        return (
            ProductionRun.objects.filter(
                work_date=self.plan.day, machine=self.machine, shift=self.shift, product=self.product,
            ).aggregate(t=models.Sum("qty_out"))["t"] or ZERO
        )


class RunStart(models.Model):
    """A run started on the floor and not finished yet. Finishing makes the ProductionRun (and lot no)."""

    stage = models.CharField(max_length=10, choices=STAGE_CHOICES)
    machine = models.ForeignKey(Machine, on_delete=models.PROTECT, related_name="+")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    operator = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="+")
    shift = models.CharField(max_length=6, choices=ProductionRun.Shift.choices, default="day")
    plan_line = models.ForeignKey(PlanLine, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    started_at = models.DateTimeField(default=timezone.now)
    run = models.OneToOneField(ProductionRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="start")
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.machine.code} {self.product.name} {self.started_at:%d-%m %H:%M}"

    @transaction.atomic
    def finish(self, *, qty_out, scrap_qty=ZERO, scrap_reason=None, user=None, inputs=None):
        if self.run_id:
            return self.run
        run = ProductionRun.record(
            stage=self.stage, product=self.product, machine=self.machine,
            work_date=timezone.localdate(), shift=self.shift, operator=self.operator,
            qty_out=qty_out, scrap_qty=scrap_qty, scrap_reason=scrap_reason,
            remarks=f"Started {timezone.localtime(self.started_at):%H:%M}", user=user, inputs=inputs,
        )
        self.run = run
        self.save(update_fields=["run"])
        return run


class Downtime(models.Model):
    class Reason(models.TextChoices):
        POWER = "power", "Power cut"
        BREAKDOWN = "breakdown", "Breakdown"
        MATERIAL = "material", "No material"
        CHANGEOVER = "changeover", "Changeover / die change"
        OPERATOR = "operator", "No operator"
        OTHER = "other", "Other"

    machine = models.ForeignKey(Machine, on_delete=models.PROTECT, related_name="downtimes")
    reason = models.CharField(max_length=12, choices=Reason.choices)
    started_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    operator = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=160, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.machine.code} {self.get_reason_display()}"

    @property
    def minutes(self):
        end = self.ended_at or timezone.now()
        return max(0, int((end - self.started_at).total_seconds() // 60))


class CostSetting(models.Model):
    """Conversion cost (power, labour, overheads) per kg made at each stage."""

    stage = models.CharField(max_length=10, unique=True, choices=STAGE_CHOICES)
    conversion_per_kg = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.get_stage_display()}: Rs {self.conversion_per_kg}/kg"

    @classmethod
    def ensure_defaults(cls):
        for key in STAGES:
            cls.objects.get_or_create(stage=key)


class CostSheet(models.Model):
    """Saved monthly cost roll-up for a product (see production.costing)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="cost_sheets")
    month = models.CharField(max_length=7)
    qty_made = models.DecimalField(max_digits=14, decimal_places=3, default=ZERO)
    material = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    conversion = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4, default=ZERO)
    standard_unit_cost = models.DecimalField(max_digits=12, decimal_places=4, default=ZERO)
    source = models.CharField(max_length=10, default="standard")
    detail = models.JSONField(default=list, blank=True)
    made_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("product", "month")]
        ordering = ["-month", "product__name"]
