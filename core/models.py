"""Orflax Stockflow core models.

Stock truth lives in StockLedger (append-only). Everything else references it.
Qty identity is Product.unit — see core.stock.StockQty. Writers fill one ledger
column; readers expose a single qty + unit. Rows are never rewritten.
Entry: weigh lines add finished stock and auto-consume raw materials per BOM.
Dispatch: gate QR scan (or auto from bill) removes stock in the product's unit.
Returnable packing material is optional per category — see PackingMaterial.
"""

from datetime import datetime, time, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

# Bill-adjust rows with no Bill/Purchase FK and this bill_no settle the party's
# master opening balance.
OPENING_ADJUST_NO = "Opening Bal."

# Indian vehicle registrations: standard (MH12AB1234, DL1CAA1111) and
# Bharat series (22BH1234AB). Spaces/hyphens are stripped before validation.
VEHICLE_NUMBER_REGEX = r"^([A-Z]{2}\d{1,2}[A-Z]{1,3}\d{4}|\d{2}BH\d{4}[A-Z]{1,2})$"

vehicle_number_validator = RegexValidator(
    regex=VEHICLE_NUMBER_REGEX,
    message="Vehicle number must be a valid Indian registration, e.g. MH12AB1234 or 22BH1234AB.",
)


def sync_defaults(model, key: str, rows: dict) -> None:
    """Seed rows keyed by ``key``; one SELECT, and writes only missing or drifted rows."""
    existing = {getattr(o, key): o for o in model.objects.filter(**{f"{key}__in": list(rows)})}
    for value, fields in rows.items():
        obj = existing.get(value)
        if obj is None:
            model.objects.create(**{key: value}, **fields)
        elif any(getattr(obj, f) != v for f, v in fields.items()):
            for f, v in fields.items():
                setattr(obj, f, v)
            obj.save()


def normalize_vehicle_number(raw: str) -> str:
    return (raw or "").upper().replace(" ", "").replace("-", "")


def local_noon(day):
    """Date → timezone-aware noon so the calendar day survives UTC storage."""
    if day is None:
        return None
    naive = datetime.combine(day, time(12, 0))
    if timezone.is_naive(naive):
        return timezone.make_aware(naive, timezone.get_current_timezone())
    return naive


def stamp_created_at(pks, day):
    """Backdate auto_now_add timestamps. ``created_at`` cannot be set on insert."""
    when = local_noon(day)
    if when is None:
        return 0
    ids = [pk for pk in (pks or []) if pk]
    if not ids:
        return 0
    return StockLedger.objects.filter(pk__in=ids).update(created_at=when)


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
         "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen",
         "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n: int) -> str:
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))


def _num_words(n: int) -> str:
    """Indian numbering: crore / lakh / thousand / hundred."""
    if n == 0:
        return "Zero"
    parts = []
    for div, label in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        q, n = divmod(n, div)
        if q:
            parts.append(f"{_num_words(q) if q >= 100 else _two(q)} {label}")
    if n:
        parts.append(_two(n))
    return " ".join(parts)


def rupees_in_words(amount) -> str:
    from decimal import Decimal as D

    amount = D(amount).quantize(D("0.01"))
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    words = f"Rupees {_num_words(rupees)}"
    if paise:
        words += f" and {_two(paise)} Paise"
    return words + " Only"


def financial_year_label(day=None, start_month: int = 4) -> str:
    """Indian FY label used on sales bills: 14/07/2026 → ``26-27`` (April start)."""
    day = day or timezone.localdate()
    start_year = day.year if day.month >= start_month else day.year - 1
    return f"{start_year % 100:02d}-{(start_year + 1) % 100:02d}"


class EntryMode(models.TextChoices):
    MACHINE = "machine", "Machine (scale PRINT)"
    MANUAL = "manual", "Manual entry"


class Unit(models.Model):
    """Unit of measure for products / BOM / stock. Standards seeded; users can add more.

    ``code`` is what the office types and what prints. ``uqc`` is the government
    Unit Quantity Code sent to the e-invoice portal — the IRP accepts nothing
    outside its own list, so KG goes out as KGS and ROLL as ROL.
    """

    # Government UQC list (NIC e-invoice / GSTR schema).
    UQC_CHOICES = [
        ("BAG", "BAGS"), ("BAL", "BALE"), ("BDL", "BUNDLES"), ("BKL", "BUCKLES"),
        ("BOU", "BILLIONS OF UNITS"), ("BOX", "BOX"), ("BTL", "BOTTLES"), ("BUN", "BUNCHES"),
        ("CAN", "CANS"), ("CBM", "CUBIC METERS"), ("CCM", "CUBIC CENTIMETERS"),
        ("CMS", "CENTIMETERS"), ("CTN", "CARTONS"), ("DOZ", "DOZENS"), ("DRM", "DRUMS"),
        ("GGK", "GREAT GROSS"), ("GMS", "GRAMMES"), ("GRS", "GROSS"), ("GYD", "GROSS YARDS"),
        ("KGS", "KILOGRAMS"), ("KLR", "KILOLITRE"), ("KME", "KILOMETRE"), ("MLT", "MILLILITRE"),
        ("MTR", "METERS"), ("MTS", "METRIC TON"), ("NOS", "NUMBERS"), ("PAC", "PACKS"),
        ("PCS", "PIECES"), ("PRS", "PAIRS"), ("QTL", "QUINTAL"), ("ROL", "ROLLS"),
        ("SET", "SETS"), ("SQF", "SQUARE FEET"), ("SQM", "SQUARE METERS"), ("SQY", "SQUARE YARDS"),
        ("TBS", "TABLETS"), ("TGM", "TEN GROSS"), ("THD", "THOUSANDS"), ("TON", "TONNES"),
        ("TUB", "TUBES"), ("UGS", "US GALLONS"), ("UNT", "UNITS"), ("YDS", "YARDS"),
        ("OTH", "OTHERS"),
    ]

    # code, name, is_weight, uqc
    STANDARD = [
        ("NOS", "Numbers", False, "NOS"),
        ("PCS", "Pieces", False, "PCS"),
        ("KG", "Kilogram", True, "KGS"),
        ("G", "Gram", True, "GMS"),
        ("MTR", "Meter", False, "MTR"),
        ("CM", "Centimeter", False, "CMS"),
        ("LTR", "Litre", False, "OTH"),
        ("ML", "Millilitre", False, "MLT"),
        ("BOX", "Box", False, "BOX"),
        ("SET", "Set", False, "SET"),
        ("ROLL", "Roll", False, "ROL"),
        ("BAG", "Bag", False, "BAG"),
        ("PAIR", "Pair", False, "PRS"),
        ("DOZ", "Dozen", False, "DOZ"),
    ]

    code = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=40)
    uqc = models.CharField(
        max_length=3, blank=True, choices=UQC_CHOICES, verbose_name="UQC (e-invoice)",
        help_text="Government unit code sent to the e-invoice portal. Required to raise an IRN.",
    )
    is_weight = models.BooleanField(
        default=False,
        help_text="If true, stock movements use kg column; else units column.",
    )
    is_standard = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        self.name = (self.name or self.code).strip()
        super().save(*args, **kwargs)

    @classmethod
    def ensure_standards(cls):
        sync_defaults(cls, "code", {
            code: {
                "name": name, "is_weight": is_weight, "uqc": uqc,
                "is_standard": True, "is_active": True,
            }
            for code, name, is_weight, uqc in cls.STANDARD
        })

    @classmethod
    def get_nos(cls) -> "Unit":
        cls.ensure_standards()
        return cls.objects.get(code="NOS")


class ProductQuerySet(models.QuerySet):
    """Picker / search filters shared by every product dropdown and the search API."""

    def for_picker(self, stage=None, can_sell=None, can_buy=None, can_make=None):
        """Restrict to stages (comma string or list) and/or capability flags.

        Every argument is optional; ``None`` / blank means "do not filter".
        """
        qs = self
        stages = Product.parse_stages(stage)
        if stages:
            qs = qs.filter(stage__in=stages)
        for name, val in (("can_sell", can_sell), ("can_buy", can_buy), ("can_make", can_make)):
            if val is not None:
                qs = qs.filter(**{name: bool(val)})
        return qs

    def from_params(self, params):
        """Apply ``stage=a,b`` / ``can_sell=1`` / ``can_buy=1`` / ``can_make=1`` from a QueryDict."""
        def flag(key):
            raw = (params.get(key) or "").strip().lower()
            if raw in ("1", "true", "yes", "on"):
                return True
            if raw in ("0", "false", "no", "off"):
                return False
            return None

        return self.for_picker(
            stage=params.get("stage"), can_sell=flag("can_sell"),
            can_buy=flag("can_buy"), can_make=flag("can_make"),
        )


class Product(models.Model):
    """SKU master. Standard (catalog) or customised (linked to one customer/supplier).

    Every product has a ``stage`` (chemical → raw → compound → bare wire → finished,
    plus packing) and can be bought / made / sold per the ``can_*`` flags.
    ``goods_type`` (raw vs finished) is derived from the stage on every save.
    Unique business key is ``code``: stage prefix + 4 digits, e.g. RM-0001
    (immutable; sequence is per prefix and shared by standard / customised SKUs).
    """

    class ProductType(models.TextChoices):
        STANDARD = "standard", "Standard"
        CUSTOMISED = "customised", "Customised"

    class GoodsType(models.TextChoices):
        RAW_MATERIAL = "raw_material", "Raw Material"
        FINISHED_GOODS = "finished_goods", "Finished Goods"

    class Stage(models.TextChoices):
        CHEMICAL = "chemical", "Chemical (for PVC compound)"
        RAW = "raw", "Raw material (copper rod, aluminium)"
        COMPOUND = "compound", "PVC compound"
        BARE = "bare", "Bare wire (drawn)"
        FINISHED = "finished", "Finished wire / cable"
        PACKING = "packing", "Packing material"

    class Metal(models.TextChoices):
        COPPER = "copper", "Copper"
        ALUMINIUM = "aluminium", "Aluminium"

    CODE_DIGITS = 4
    STAGE_PREFIX = {
        "chemical": "CH", "raw": "RM", "compound": "PC",
        "bare": "BW", "finished": "FW", "packing": "PK",
    }
    # (can_buy, can_make, can_sell) given to a new product of each stage.
    STAGE_FLAGS = {
        "chemical": (True, False, False),
        "raw": (True, False, False),
        "compound": (True, True, True),
        "bare": (True, True, True),
        "finished": (False, True, True),
        "packing": (True, False, False),
    }
    STAGE_GOODS_TYPE = {
        "chemical": "raw_material", "raw": "raw_material", "packing": "raw_material",
        "compound": "finished_goods", "bare": "finished_goods", "finished": "finished_goods",
    }
    # Stages that carry copper / size / cores in the spec block.
    WIRE_STAGES = ("bare", "finished")

    name = models.CharField(max_length=120)
    code = models.CharField(
        max_length=16, unique=True,
        help_text="Unique immutable code: stage prefix + 4 digits (RM-0001). Never changed after create.",
    )
    stage = models.CharField(
        max_length=10, choices=Stage.choices, blank=True, default="", db_index=True,
        help_text="Where this product sits in the copper-wire chain. Sets the code prefix and defaults.",
    )
    can_buy = models.BooleanField(default=False, help_text="Bought from suppliers.")
    can_make = models.BooleanField(default=False, help_text="Made in our factory.")
    can_sell = models.BooleanField(default=False, help_text="Sold to customers.")
    product_type = models.CharField(
        max_length=12, choices=ProductType.choices, default=ProductType.STANDARD,
    )
    party = models.ForeignKey(
        "Party", null=True, blank=True, on_delete=models.PROTECT,
        related_name="custom_products",
        help_text="Required for customised products — link to customer or supplier.",
    )
    category = models.ForeignKey(
        "ProductCategory", null=True, blank=True, on_delete=models.PROTECT,
        related_name="products",
        help_text="Legacy rate-engine family. Unused in the office UI.",
    )
    goods_type = models.CharField(
        max_length=20,
        choices=GoodsType.choices,
        blank=True,
        default="",
        db_index=True,
        help_text="Derived from stage on save: chemical / raw / packing = Raw Material, the rest Finished Goods.",
    )
    unit_weight_kg = models.DecimalField(
        max_digits=10, decimal_places=3, null=True, blank=True,
        help_text="Optional nominal weight of one unit (kg).",
    )
    unit = models.ForeignKey(
        Unit, on_delete=models.PROTECT, related_name="products",
        null=True, blank=True,
        help_text="Unit of measure — used in billing, dispatch, production, BOM.",
    )
    sale_rate = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0"),
        help_text="Legacy field; rates are entered at billing / dispatch, not on the product master.",
    )
    hsn_code = models.CharField(max_length=10, blank=True)
    gst_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))
    # ERP spec block — all optional.
    metal = models.CharField(max_length=10, choices=Metal.choices, blank=True, default="")
    erp_category = models.CharField(
        max_length=14, blank=True, default="",
        help_text="ERP product category (raw_cu, raw_al, consumable, …). Decides which booking types take it.",
    )
    size_sqmm = models.DecimalField(
        "Size (sq.mm)", max_digits=6, decimal_places=2, null=True, blank=True,
    )
    cores = models.PositiveSmallIntegerField(null=True, blank=True)
    coil_length_m = models.PositiveSmallIntegerField("Coil length (m)", null=True, blank=True)
    cu_kg_per_km = models.DecimalField(
        "Copper kg per km", max_digits=8, decimal_places=3, null=True, blank=True,
        help_text="Standard conductor weight, used for the overweight check and costing.",
    )
    pack_qty = models.DecimalField(
        "Pack size", max_digits=10, decimal_places=3, null=True, blank=True,
        help_text="How much goes in one pack, in this product's unit (e.g. 90 m per coil).",
    )
    std_cost = models.DecimalField(
        "Standard cost", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Cost per unit used for stock value and count variance.",
    )
    min_cover_months = models.DecimalField(
        "Minimum stock (months of use)", max_digits=4, decimal_places=1, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0"))],
        help_text="Warn when stock falls below this many months of normal use.",
    )
    is_active = models.BooleanField(default=True)
    erp_id = models.BigIntegerField(
        null=True, blank=True, unique=True, editable=False,
        help_text="Orflax ERP product this row mirrors. The ERP owns its master fields.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    cached_stock = models.DecimalField(
        max_digits=14, decimal_places=3, default=Decimal("0"), editable=False,
        help_text="Write-time projection of on-hand qty in the product's unit. "
                  "StockLedger stays the source of truth; maintained transactionally.",
    )

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["product_type", "name"]
        indexes = [models.Index(fields=["is_active", "cached_stock"])]

    def __str__(self):
        return f"{self.name} ({self.code})" if self.code else self.name

    def effective_goods_type(self) -> str:
        if self.goods_type:
            return self.goods_type
        if self.category_id:
            return self.category.goods_type or ""
        return ""

    def goods_type_label(self) -> str:
        return dict(self.GoodsType.choices).get(self.effective_goods_type(), "")

    @classmethod
    def goods_type_q(cls, goods_type: str):
        from django.db.models import Q
        if not goods_type:
            return Q()
        return Q(goods_type=goods_type) | (
            Q(goods_type="") & Q(category__goods_type=goods_type)
        )

    @classmethod
    def parse_stages(cls, raw) -> list[str]:
        """``"raw,bare"`` / list → valid stage keys (unknown values dropped)."""
        if not raw:
            return []
        parts = raw.split(",") if isinstance(raw, str) else list(raw)
        valid = set(cls.Stage.values)
        return [p.strip() for p in parts if p and p.strip() in valid]

    @classmethod
    def stage_for_goods_type(cls, goods_type: str) -> str:
        """Legacy goods_type → stage (raw_material → raw, otherwise finished)."""
        return "raw" if goods_type == cls.GoodsType.RAW_MATERIAL else "finished"

    @classmethod
    def stage_defaults(cls, stage: str) -> dict:
        buy, make, sell = cls.STAGE_FLAGS.get(stage, cls.STAGE_FLAGS["finished"])
        return {"can_buy": buy, "can_make": make, "can_sell": sell}

    @classmethod
    def code_prefix(cls, stage: str = "") -> str:
        return cls.STAGE_PREFIX.get(stage or "", cls.STAGE_PREFIX["finished"])

    @classmethod
    def next_code(cls, stage: str = "finished", *, lock: bool = False) -> str:
        """Next free code for the stage prefix: RM-0001, RM-0002 … Always incremental.

        ``lock=True`` (used by save) row-locks the prefix's existing rows so two
        concurrent creates serialise instead of both taking the same number.
        """
        prefix = f"{cls.code_prefix(stage)}-"
        qs = cls.objects.filter(code__startswith=prefix)
        if lock:
            qs = qs.select_for_update()
        max_seq = 0
        for code in qs.values_list("code", flat=True):
            suffix = (code or "")[len(prefix):]
            if suffix.isdigit():
                max_seq = max(max_seq, int(suffix))
        return f"{prefix}{max_seq + 1:0{cls.CODE_DIGITS}d}"

    def ensure_code(self):
        """Assign code only once. Never change an existing code (or product_type)."""
        if self.pk:
            row = (
                type(self).objects.filter(pk=self.pk)
                .values_list("code", "product_type").first()
            )
            if row and row[0]:
                self.code = row[0]
                self.product_type = row[1]
                return
        self.code = self.next_code(self.stage, lock=True)

    def clean(self):
        if self.product_type == self.ProductType.CUSTOMISED:
            if not self.party_id:
                raise ValidationError({"party": "Customised products must be linked to a customer or supplier."})
        else:
            self.party = None

    def resolve_stage(self) -> str:
        """Stage to store: explicit, else inferred from legacy goods_type (blank → finished)."""
        if self.stage:
            return self.stage
        return self.stage_for_goods_type(self.effective_goods_type())

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.product_type != self.ProductType.CUSTOMISED:
            self.party = None
        if not self.unit_id:
            self.unit = Unit.get_nos()
        adding = self._state.adding
        self.stage = self.resolve_stage()
        self.goods_type = self.STAGE_GOODS_TYPE[self.stage]
        if adding and not (self.can_buy or self.can_make or self.can_sell):
            for k, v in self.stage_defaults(self.stage).items():
                setattr(self, k, v)
        self.ensure_code()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = {*update_fields, "stage", "goods_type", "code"}
        super().save(*args, **kwargs)

    def makes_from(self, seen=None) -> set:
        """Ids of every product that goes into this one, at any depth (BOM walk)."""
        seen = seen if seen is not None else set()
        for line in self.bom_lines.select_related("raw_material"):
            if line.raw_material_id not in seen:
                seen.add(line.raw_material_id)
                line.raw_material.makes_from(seen)
        return seen

    @property
    def is_customised(self) -> bool:
        return self.product_type == self.ProductType.CUSTOMISED

    @property
    def stock_units(self) -> Decimal:
        agg = self.ledger_rows.aggregate(u=models.Sum("delta_units"))
        return agg["u"] or Decimal("0")

    @property
    def stock_kg(self) -> Decimal:
        agg = self.ledger_rows.aggregate(w=models.Sum("delta_kg"))
        return agg["w"] or Decimal("0")

    def qty_to_deltas(self, qty) -> tuple[Decimal, Decimal]:
        """Qty in this product's unit → ledger columns."""
        from .stock import StockQty

        return StockQty.to_deltas(self, qty)

    @property
    def stock_qty(self) -> Decimal:
        """On-hand in this product's unit. Weight SKUs: kg, with units fallback for legacy rows."""
        from .stock import StockQty

        if StockQty.is_weight(self):
            agg = self.ledger_rows.aggregate(q=models.Sum(StockQty.ledger_qty_sum()))
            return agg["q"] or Decimal("0")
        return self.stock_units

    @property
    def on_hand(self) -> Decimal:
        """Balance in the product's own unit (KG, NOS, …)."""
        return self.stock_qty

    @property
    def cached_on_hand(self) -> Decimal:
        """Denormalized on-hand from ``cached_stock``. One indexed PK read, no ledger scan.

        Always re-fetches the column (like :pyattr:`Party.current_balance`) so a
        long-lived instance stays correct after stock writes. Kept exactly equal to
        :pyattr:`stock_qty` by the StockLedger create signal
        (see ``signals.stock_ledger_bump_cached_stock``).
        On high-traffic lists read the already-loaded ``cached_stock`` column
        directly to avoid even this lookup.
        """
        if not self.pk:
            return self.cached_stock if self.cached_stock is not None else Decimal("0")
        val = (
            type(self).objects.filter(pk=self.pk)
            .values_list("cached_stock", flat=True).first()
        )
        if val is None:
            return self.stock_qty
        return val

    def reserved_qty(self) -> Decimal:
        """Qty still held by reserved *sale* bookings (booked − billed). Overlay — not ledger."""
        return Booking.reserved_qty_map([self.pk]).get(self.pk, Decimal("0"))

    def available_qty(self) -> Decimal:
        """On-hand minus active booking holds. Never negative (over-commit shows as shortage)."""
        avail = self.on_hand - self.reserved_qty()
        return avail if avail > 0 else Decimal("0")

    def delete_blockers(self) -> list[str]:
        """Cannot delete while live stock or operational docs still point here.

        Net-zero leftover ledger / price-book rows are cleared in delete() so
        they do not 500. Slips, purchases, bookings, production, and BOM use
        stay PROTECT — those must be removed first.
        """
        blockers = []
        units = self.stock_units
        kg = self.stock_kg
        if units != 0 or kg != 0:
            blockers.append(
                f"Stock ledger not clear: {units} units / {kg} kg (must both be 0)."
            )
        used_in = list(
            self.used_in_boms.select_related("finished_product")
            .values_list("finished_product__code", "finished_product__name")
        )
        if used_in:
            names = ", ".join(f"{c} ({n})" for c, n in used_in[:8])
            more = f" (+{len(used_in) - 8} more)" if len(used_in) > 8 else ""
            blockers.append(f"Used as raw material in: {names}{more}.")

        def _n(qs, singular, plural=None):
            n = qs.count()
            if n:
                blockers.append(f"{n} {singular if n == 1 else (plural or singular + 's')}.")

        _n(self.entry_batches.all(), "production batch", "production batches")
        _n(self.production_lines.all(), "production entry line")
        _n(self.dispatchline_set.all(), "dispatch line")
        _n(self.booking_lines.all(), "booking line")
        _n(self.booking_materials.all(), "booking material line")
        _n(self.purchaseline_set.all(), "purchase line")
        return blockers

    def can_delete(self) -> bool:
        return not self.delete_blockers()

    def delete(self, *args, **kwargs):
        if self.pk and self.delete_blockers():
            from django.db.models.deletion import ProtectedError

            raise ProtectedError(
                "Cannot delete product while related records exist.",
                {self},
            )
        if self.pk:
            self.price_history.all().delete()
            self.ledger_rows.all().delete()
        super().delete(*args, **kwargs)


class BomLine(models.Model):
    """Composition: raw material consumed per ONE unit of the finished product.

    ``qty_per_unit`` is in the raw material's own unit (KG, NOS, MTR, …).
    Production entry deducts this × finished units. Dispatch / bill also
    deducts it × billed qty when those finished units were never produced
    (box of copper: 1 BOX out → composition KG of copper out).
    """

    finished_product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="bom_lines",
    )
    raw_material = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="used_in_boms",
    )
    qty_per_unit = models.DecimalField(
        max_digits=12, decimal_places=4, validators=[MinValueValidator(Decimal("0.0001"))],
        help_text="Qty of raw material (in raw's unit) consumed to make one finished unit.",
    )

    class Meta:
        unique_together = [("finished_product", "raw_material")]

    def clean(self):
        if (
            self.finished_product_id
            and self.raw_material_id
            and self.finished_product_id == self.raw_material_id
        ):
            raise ValidationError({"raw_material": "A product cannot be its own raw material."})

    def __str__(self):
        u = self.raw_material.unit.code if self.raw_material_id and self.raw_material.unit_id else "?"
        return f"{self.finished_product.code}: {self.qty_per_unit} {u} {self.raw_material.code}/unit"

    def consume_deltas(self, finished_qty) -> tuple[Decimal, Decimal]:
        """Raw ledger deltas for this many finished units (finished product's unit)."""
        from .stock import StockQty

        qty = self.qty_per_unit * Decimal(finished_qty)
        du, dk = StockQty.to_deltas(self.raw_material, qty)
        return -du, -dk


class CompanyProfile(models.Model):
    """Singleton: our own identity printed on invoices and slips."""

    name = models.CharField(max_length=160, default="ORFLAX (INDIA) PVT. LTD.")
    legal_name = models.CharField(
        max_length=160, blank=True,
        help_text="Name as registered on the GSTIN. Sent to the e-invoice portal; falls back to the name above.",
    )
    gstin = models.CharField(max_length=15, blank=True)
    address = models.TextField(blank=True, help_text="Free text — printed on invoices and slips.")
    # Discrete address, required by the e-invoice schema (free text above is not accepted).
    address_line1 = models.CharField(max_length=100, blank=True, verbose_name="Address line 1")
    address_line2 = models.CharField(max_length=100, blank=True, verbose_name="Address line 2")
    city = models.CharField(max_length=60, blank=True, verbose_name="City / location")
    pin = models.CharField(max_length=6, blank=True, verbose_name="PIN code")
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    state_code = models.CharField(
        max_length=2, default="27",
        help_text="Two-digit GST state code; decides CGST+SGST vs IGST on bills.",
    )
    bank_details = models.TextField(blank=True, help_text="Printed on invoices.")

    # Sales bill numbering: financial-year series like 26-27/008636
    fy_start_month = models.PositiveSmallIntegerField(
        default=4, validators=[MinValueValidator(1), MaxValueValidator(12)],
        verbose_name="FY starts in month",
        help_text="4 = April (Indian financial year).",
    )
    bill_number_digits = models.PositiveSmallIntegerField(
        default=6, validators=[MinValueValidator(1), MaxValueValidator(10)],
        verbose_name="Bill serial digits",
        help_text="26-27/XXXXXX → 6 digits.",
    )
    bill_number_start = models.PositiveIntegerField(
        default=1,
        verbose_name="First serial of a new FY",
        help_text="Set to continue an existing INTAC series, e.g. 8636.",
    )
    low_stock_threshold = models.DecimalField(
        max_digits=12, decimal_places=3, default=Decimal("0"),
        verbose_name="Low-stock alert below",
        help_text="Notify when on-hand (kg if the product unit is weight, else units) "
                  "falls below this. 0 = alerts off.",
    )

    # Twice-monthly salary. Day 0 = last day of the month.
    salary_p1_start_day = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(28)],
        verbose_name="Salary period 1 starts (day)",
    )
    salary_p1_end_day = models.PositiveSmallIntegerField(
        default=15, validators=[MaxValueValidator(31)],
        verbose_name="Salary period 1 ends (day)",
        help_text="1–31. Period 1 default is 1st–15th.",
    )
    salary_p1_due_day = models.PositiveSmallIntegerField(
        default=15, validators=[MaxValueValidator(31)],
        verbose_name="First salary due day",
        help_text="Day of month the first salary is due. 0 = last day of month.",
    )
    salary_p2_start_day = models.PositiveSmallIntegerField(
        default=16, validators=[MinValueValidator(1), MaxValueValidator(31)],
        verbose_name="Salary period 2 starts (day)",
    )
    salary_p2_end_day = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(31)],
        verbose_name="Salary period 2 ends (day)",
        help_text="0 = last day of month.",
    )
    salary_p2_due_day = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(31)],
        verbose_name="Second salary due day",
        help_text="0 = last day of month.",
    )
    salary_p1_share_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("50"),
        verbose_name="Period 1 share of monthly salary %",
        help_text="Period 2 gets the remainder. 50/50 is the default.",
    )
    electricity_reminder_days = models.PositiveSmallIntegerField(
        default=3, validators=[MaxValueValidator(30)],
        verbose_name="Electricity reminder days before due",
    )
    salary_reminder_days = models.PositiveSmallIntegerField(
        default=2, validators=[MaxValueValidator(14)],
        verbose_name="Salary reminder days before due",
    )
    cash_opening_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="Cash in hand (opening)",
        help_text="Physical cash at the start of the date below. Cash Balance = this + cash receipts − cash payments from that date.",
    )
    cash_opening_date = models.DateField(
        null=True, blank=True,
        verbose_name="Cash in hand as on",
        help_text="Blank = count every cash voucher ever entered.",
    )

    class Meta:
        verbose_name_plural = "company profile"

    def __str__(self):
        return self.name

    @classmethod
    def get(cls) -> "CompanyProfile":
        obj = cls.objects.first()
        return obj if obj else cls.objects.create()


class Party(models.Model):
    """Customer or supplier ledger account — INTAC-style master fields."""

    class Type(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        SUPPLIER = "supplier", "Supplier"
        BOTH = "both", "Customer & supplier"

    class OpeningSide(models.TextChoices):
        DR = "Dr", "Dr"
        CR = "Cr", "Cr"

    name = models.CharField(max_length=160)
    code = models.CharField(
        max_length=32, unique=True,
        help_text="Unique immutable code. Auto CUST000001 / SUP000001 — never changed after create.",
    )
    party_type = models.CharField(max_length=10, choices=Type.choices, default=Type.CUSTOMER)

    address_line1 = models.CharField(max_length=120, blank=True)
    address_line2 = models.CharField(max_length=120, blank=True)
    address_line3 = models.CharField(max_length=120, blank=True)
    address = models.TextField(blank=True, help_text="Joined address lines; kept for prints/ledgers.")
    phone = models.CharField(max_length=30, blank=True)
    fax = models.CharField(max_length=30, blank=True)
    mobile = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    telex = models.CharField(max_length=40, blank=True)

    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=80, blank=True)
    pin = models.CharField(max_length=10, blank=True)

    opening_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    opening_side = models.CharField(max_length=2, choices=OpeningSide.choices, default=OpeningSide.DR, blank=True)
    opening_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        help_text="Signed: positive = party owes us (Dr). Negative = we owe (Cr).",
    )
    cached_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        editable=False,
        help_text="Write-time projection of current_balance. Ledger rows stay source of truth.",
    )
    credit_days = models.PositiveSmallIntegerField(default=0)
    interest_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    credit_limit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))

    aadhar = models.CharField(max_length=20, blank=True)
    cst_no = models.CharField(max_length=40, blank=True)
    pan_no = models.CharField(max_length=20, blank=True)
    tin_no = models.CharField(max_length=40, blank=True)
    gstin = models.CharField(max_length=15, blank=True)
    gst_applicable_date = models.DateField(null=True, blank=True)
    category = models.CharField(max_length=60, blank=True)
    state_code = models.CharField(
        max_length=2, blank=True,
        help_text="Two-digit GST state code (first 2 digits of GSTIN).",
    )

    bank = models.CharField(max_length=120, blank=True)
    transport = models.CharField(max_length=120, blank=True)
    contact_person = models.CharField(max_length=80, blank=True)

    is_active = models.BooleanField(default=True)
    erp_id = models.BigIntegerField(
        null=True, blank=True, unique=True, editable=False,
        help_text="Orflax ERP party this row mirrors. The ERP owns its master fields.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "parties"

    def __str__(self):
        return f"{self.name} ({self.code})" if self.code else self.name

    @classmethod
    def code_prefix(cls, party_type: str) -> str:
        if party_type == cls.Type.SUPPLIER:
            return "SUP"
        return "CUST"  # customer and both

    @classmethod
    def next_code(cls, party_type: str = "customer") -> str:
        """Next unique code: CUST000001 / SUP000001 (prefix + 6 digits). Always incremental."""
        prefix = cls.code_prefix(party_type)
        max_seq = 0
        for code in cls.objects.filter(code__istartswith=prefix).values_list("code", flat=True):
            code = (code or "").strip().upper()
            if len(code) == len(prefix) + 6 and code.startswith(prefix) and code[len(prefix):].isdigit():
                max_seq = max(max_seq, int(code[len(prefix):]))
            elif code.startswith(prefix) and code[len(prefix):].isdigit():
                max_seq = max(max_seq, int(code[len(prefix):]))
        seq = max_seq + 1
        while True:
            candidate = f"{prefix}{seq:06d}"
            if not cls.objects.filter(code__iexact=candidate).exists():
                return candidate
            seq += 1

    def ensure_code(self):
        """Assign code only once. Never change an existing code."""
        if self.pk:
            existing = (
                type(self).objects.filter(pk=self.pk).values_list("code", flat=True).first()
            )
            if existing:
                self.code = existing
                return
        # New record — always mint the next incremental code (ignore any posted value)
        self.code = self.next_code(self.party_type or self.Type.CUSTOMER)

    def sync_address_and_opening(self):
        lines = [self.address_line1, self.address_line2, self.address_line3]
        self.address = "\n".join(l for l in lines if l).strip()
        amt = abs(self.opening_amount or Decimal("0"))
        if self.opening_side == self.OpeningSide.CR:
            self.opening_balance = -amt
        else:
            self.opening_balance = amt

    def save(self, *args, **kwargs):
        self.ensure_code()
        self.sync_address_and_opening()
        if not self.state_code and len(self.gstin) == 15:
            self.state_code = self.gstin[:2]
        creating = self.pk is None
        opening_changed = False
        if creating:
            self.cached_balance = self.opening_balance or Decimal("0")
        else:
            prev = type(self).objects.filter(pk=self.pk).values_list("opening_balance", flat=True).first()
            opening_changed = prev is not None and prev != self.opening_balance
        super().save(*args, **kwargs)
        if opening_changed:
            from . import auto_adjust
            from .party_balance import refresh_cached_balance
            refresh_cached_balance(self.pk, reset_snapshots=True)
            auto_adjust.schedule(self.pk)

    @property
    def is_customer(self) -> bool:
        return self.party_type in (self.Type.CUSTOMER, self.Type.BOTH)

    @property
    def is_supplier(self) -> bool:
        return self.party_type in (self.Type.SUPPLIER, self.Type.BOTH)

    def delete_blockers(self) -> list[str]:
        """Cannot delete while ledger is open or related records still point here.

        Related bills/purchases/slips use on_delete=PROTECT. A ₹0 balance is
        not enough — deleting the master would 500.
        """
        blockers = []
        bal = self.current_balance
        if bal != 0:
            side = "Dr" if bal > 0 else "Cr"
            blockers.append(f"Ledger balance is ₹{abs(bal):.2f} {side} (must be 0).")

        def _n(qs, singular, plural=None):
            n = qs.count()
            if n:
                blockers.append(f"{n} {singular if n == 1 else (plural or singular + 's')}.")

        _n(self.bills.all(), "sales bill")
        _n(self.purchases.all(), "purchase")
        _n(self.vouchers.all(), "receipt/payment voucher")
        extra_lines = self.voucher_lines.exclude(voucher__party_id=self.pk)
        _n(extra_lines, "voucher line")
        _n(self.dispatches.all(), "dispatch slip")
        _n(self.bookings.all(), "booking")
        _n(self.custom_products.all(), "customised product")
        return blockers

    def can_delete(self) -> bool:
        return not self.delete_blockers()

    def _ledger_querysets(self, date_from=None, date_to=None):
        """Filtered, ordered source streams for the party ledger (no Python merge)."""
        from django.db.models import Exists, OuterRef

        Purchase = self.purchases.model
        Line = self.voucher_lines.model
        lined = Line.objects.filter(party_id=self.pk, voucher_id=OuterRef("pk"))

        bills = self.bills.all().order_by("bill_date", "id")
        # hits_ledger == not challan
        purchases = self.purchases.exclude(
            doc_type=Purchase.DocType.CHALLAN,
        ).order_by("purchase_date", "id")
        voucher_lines = self.voucher_lines.select_related("voucher").order_by(
            "voucher__voucher_date", "id",
        )
        vouchers = self.vouchers.filter(~Exists(lined)).order_by("voucher_date", "id")
        if date_from:
            bills = bills.filter(bill_date__gte=date_from)
            purchases = purchases.filter(purchase_date__gte=date_from)
            voucher_lines = voucher_lines.filter(voucher__voucher_date__gte=date_from)
            vouchers = vouchers.filter(voucher_date__gte=date_from)
        if date_to:
            bills = bills.filter(bill_date__lte=date_to)
            purchases = purchases.filter(purchase_date__lte=date_to)
            voucher_lines = voucher_lines.filter(voucher__voucher_date__lte=date_to)
            vouchers = vouchers.filter(voucher_date__lte=date_to)
        return bills, purchases, voucher_lines, vouchers

    def ledger_row_count(self, date_from=None, date_to=None) -> int:
        """Row count for pager meta without materializing ledger dicts."""
        bills, purchases, voucher_lines, vouchers = self._ledger_querysets(date_from, date_to)
        return (
            bills.count()
            + purchases.count()
            + voucher_lines.count()
            + vouchers.count()
        )

    def ledger_rows(self, date_from=None, date_to=None, *, limit=None, offset=0):
        """Unified ledger: bills/purchases/receipts/payments as Dr/Cr rows with running balance.

        Date window loads only in-range docs. Running balance seeds from the
        snapshot+delta projection, not a full-history Python walk.

        Streams are merge-sorted (no full-list sort). With limit/offset only the
        page is retained; prefix rows are walked for balance then discarded.
        """
        import heapq

        offset = max(0, int(offset or 0))
        if limit is not None:
            limit = max(0, int(limit))
            if limit == 0:
                return []

        bills, purchases, voucher_lines, vouchers = self._ledger_querysets(date_from, date_to)

        def bill_stream():
            for bill in bills.iterator():
                if bill.is_credit:
                    debit, credit = Decimal("0"), bill.grand_total
                else:
                    debit, credit = bill.grand_total, Decimal("0")
                yield (
                    bill.bill_date,
                    0,
                    bill.pk,
                    {
                        "date": bill.bill_date,
                        "particular": bill.ledger_particular,
                        "lf": bill.sales_account or "Sales",
                        "debit": debit,
                        "credit": credit,
                        "obj": bill,
                    },
                )

        def purchase_stream():
            for pur in purchases.iterator():
                if pur.is_debit:
                    debit, credit = pur.grand_total, Decimal("0")
                else:
                    debit, credit = Decimal("0"), pur.grand_total
                yield (
                    pur.purchase_date,
                    1,
                    pur.pk,
                    {
                        "date": pur.purchase_date,
                        "particular": pur.ledger_particular,
                        "lf": pur.ledger_account_label,
                        "debit": debit,
                        "credit": credit,
                        "obj": pur,
                    },
                )

        def line_stream():
            for line in voucher_lines.iterator():
                v = line.voucher
                particular = (
                    f"{v.get_mode_display()} {v.reference}".strip()
                    + (f" — {line.narration}" if line.narration else "")
                    + f" Against Bill Nos. {v.against or '-'}"
                )
                if v.voucher_type == PartyVoucher.Type.RECEIPT:
                    debit, credit = Decimal("0"), line.amount
                else:
                    debit, credit = line.amount, Decimal("0")
                yield (
                    v.voucher_date,
                    2,
                    line.pk,
                    {
                        "date": v.voucher_date,
                        "particular": particular,
                        "lf": "CASHAC",
                        "debit": debit,
                        "credit": credit,
                        "obj": v,
                    },
                )

        def voucher_stream():
            for v in vouchers.iterator():
                if v.voucher_type == PartyVoucher.Type.RECEIPT:
                    particular = (
                        f"{v.get_mode_display()} {v.reference}".strip()
                        + f" Against Bill Nos. {v.against or '-'}"
                    )
                    debit, credit = Decimal("0"), v.amount
                else:
                    particular = (
                        f"{v.get_mode_display()} {v.reference}".strip()
                        + f" Against {v.against or '-'}"
                    )
                    debit, credit = v.amount, Decimal("0")
                yield (
                    v.voucher_date,
                    3,
                    v.pk,
                    {
                        "date": v.voucher_date,
                        "particular": particular,
                        "lf": "CASHAC",
                        "debit": debit,
                        "credit": credit,
                        "obj": v,
                    },
                )

        if date_from:
            from .party_balance import balance_as_of
            balance = balance_as_of(self.pk, date_from - timedelta(days=1))
        else:
            balance = self.opening_balance

        out = []
        for i, (_date, _kind, _pk, row) in enumerate(
            heapq.merge(bill_stream(), purchase_stream(), line_stream(), voucher_stream())
        ):
            balance += row["debit"] - row["credit"]
            if i < offset:
                continue
            row["balance"] = balance
            out.append(row)
            if limit is not None and len(out) >= limit:
                break
        return out

    def balance_as_of(self, as_of=None):
        from .party_balance import balance_as_of
        if not self.pk:
            return self.opening_balance or Decimal("0")
        return balance_as_of(self.pk, as_of)

    @property
    def current_balance(self) -> Decimal:
        """Read-model balance. Always fetched from cached_balance so long-lived instances stay correct."""
        if not self.pk:
            return self.opening_balance or Decimal("0")
        val = type(self).objects.filter(pk=self.pk).values_list("cached_balance", flat=True).first()
        if val is None:
            return self.opening_balance or Decimal("0")
        return val

    def voucher_ids(self):
        """Receipts/payments touching this party: via a line, or header-only."""
        return PartyVoucher.objects.filter(
            Q(party_id=self.pk) | Q(lines__party_id=self.pk)
        ).values("id")

    def outstanding_bills(self):
        """Open sales bills + purchases still due after prior voucher adjusts.

        The master opening balance is the oldest due: kind ``opening``, side
        ``bill`` when the party owes us (Dr) and ``purchase`` when we owe (Cr).
        Credit/debit notes without an Against doc knock off the oldest dues.
        """
        from django.db.models import Sum

        rows = []
        opening = self.opening_balance or Decimal("0")
        if opening:
            settled = (
                PartyVoucherBillAdjust.objects.filter(
                    bill__isnull=True, purchase__isnull=True,
                    bill_no=OPENING_ADJUST_NO, voucher_id__in=self.voucher_ids(),
                ).aggregate(s=Sum("adjust_amt"))["s"] or Decimal("0")
            )
            due = (abs(opening) - settled).quantize(Decimal("0.01"))
            if due > 0:
                rows.append({
                    "kind": "opening",
                    "side": "bill" if opening > 0 else "purchase",
                    "bill": None,
                    "purchase": None,
                    "bill_no": OPENING_ADJUST_NO,
                    "bill_date": None,
                    "bill_amt": abs(opening).quantize(Decimal("0.01")),
                    "due_amt": due,
                })
        notes_against = {}
        unlinked = {"bill": Decimal("0"), "purchase": Decimal("0")}
        for note in self.bills.filter(doc_type__in=Bill.CREDIT_TYPES):
            if note.against_bill_id is None:
                unlinked["bill"] += note.grand_total
                continue
            notes_against[note.against_bill_id] = (
                notes_against.get(note.against_bill_id, Decimal("0")) + note.grand_total
            )
        bills = list(
            self.bills.exclude(doc_type__in=Bill.CREDIT_TYPES).order_by("bill_date", "id")
        )
        bill_adj = {}
        if bills:
            bill_adj = {
                bid: (amt or Decimal("0"))
                for bid, amt in (
                    PartyVoucherBillAdjust.objects.filter(bill_id__in=[b.pk for b in bills])
                    .values("bill_id")
                    .annotate(s=Sum("adjust_amt"))
                    .values_list("bill_id", "s")
                )
            }
        for bill in bills:
            adjusted = bill_adj.get(bill.pk, Decimal("0"))
            credited = notes_against.get(bill.pk, Decimal("0"))
            due = (bill.grand_total - adjusted - credited).quantize(Decimal("0.01"))
            if due > 0:
                rows.append({
                    "kind": "bill",
                    "side": "bill",
                    "bill": bill,
                    "purchase": None,
                    "bill_no": bill.bill_no,
                    "bill_date": bill.bill_date,
                    "bill_amt": bill.grand_total,
                    "due_amt": due,
                })
        notes_against_pur = {}
        for note in self.purchases.filter(doc_type__in=Purchase.DEBIT_TYPES):
            if note.against_purchase_id is None:
                unlinked["purchase"] += note.grand_total
                continue
            notes_against_pur[note.against_purchase_id] = (
                notes_against_pur.get(note.against_purchase_id, Decimal("0")) + note.grand_total
            )
        purchases = [
            pur for pur in self.purchases.exclude(
                doc_type__in=Purchase.NON_PAYABLE_TYPES,
            ).order_by("purchase_date", "id")
            if pur.doc_type not in Purchase.DEBIT_TYPES
        ]
        pur_adj = {}
        legacy_adj = {}
        if purchases:
            pur_ids = [p.pk for p in purchases]
            pur_adj = {
                pid: (amt or Decimal("0"))
                for pid, amt in (
                    PartyVoucherBillAdjust.objects.filter(purchase_id__in=pur_ids)
                    .values("purchase_id")
                    .annotate(s=Sum("adjust_amt"))
                    .values_list("purchase_id", "s")
                )
            }
            # Legacy rows stored only by purchase_no text (no FK)
            legacy_adj = {
                bno: (amt or Decimal("0"))
                for bno, amt in (
                    PartyVoucherBillAdjust.objects.filter(
                        purchase__isnull=True,
                        bill__isnull=True,
                        bill_no__in=[p.purchase_no for p in purchases],
                    )
                    .values("bill_no")
                    .annotate(s=Sum("adjust_amt"))
                    .values_list("bill_no", "s")
                )
            }
        for pur in purchases:
            adjusted = pur_adj.get(pur.pk, Decimal("0"))
            if not adjusted:
                adjusted = legacy_adj.get(pur.purchase_no, Decimal("0"))
            credited = notes_against_pur.get(pur.pk, Decimal("0"))
            due = (pur.grand_total - adjusted - credited).quantize(Decimal("0.01"))
            if due > 0:
                rows.append({
                    "kind": "purchase",
                    "side": "purchase",
                    "bill": None,
                    "purchase": pur,
                    "bill_no": pur.purchase_no,
                    "bill_date": pur.purchase_date,
                    "bill_amt": pur.grand_total,
                    "due_amt": due,
                })
        rows.sort(key=lambda r: (
            r["kind"] != "opening", r["bill_date"] or timezone.localdate(), r["bill_no"],
        ))
        # Credit/debit notes with no Against doc settle the oldest dues on their side.
        for row in rows:
            take = min(row["due_amt"], unlinked[row["side"]])
            if take > 0:
                row["due_amt"] = (row["due_amt"] - take).quantize(Decimal("0.01"))
                unlinked[row["side"]] -= take
        return [r for r in rows if r["due_amt"] > 0]


class PartyBalanceSnapshot(models.Model):
    """Month/day materialization for as-of ledger queries (snapshot + delta)."""

    party = models.ForeignKey(Party, on_delete=models.CASCADE, related_name="balance_snapshots")
    as_of = models.DateField()
    balance = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["party", "as_of"], name="party_balance_snap_uniq"),
        ]

    def __str__(self):
        return f"{self.party_id} @ {self.as_of} = {self.balance}"


class StockLedger(models.Model):
    """Append-only stock movements. Positive delta = stock in."""

    class Reason(models.TextChoices):
        PRODUCTION = "production", "Production entry"
        RAW_CONSUMPTION = "raw_consumption", "Raw material consumed (BOM)"
        DISPATCH = "dispatch", "Dispatch (gate scan)"
        ADJUSTMENT = "adjustment", "Manual adjustment"
        RAW_PURCHASE = "raw_purchase", "Raw material received"
        SALES_RETURN = "sales_return", "Sales credit note return"
        PURCHASE_RETURN = "purchase_return", "Purchase debit note return"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="ledger_rows")
    delta_units = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    delta_kg = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    reason = models.CharField(max_length=20, choices=Reason.choices)
    entry_mode = models.CharField(max_length=10, choices=EntryMode.choices, default=EntryMode.MACHINE)
    weigh_line = models.ForeignKey("WeighLine", null=True, blank=True, on_delete=models.SET_NULL)
    production_line = models.ForeignKey(
        "ProductionEntryLine", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="ledger_rows",
    )
    dispatch = models.ForeignKey("Dispatch", null=True, blank=True, on_delete=models.SET_NULL)
    bill = models.ForeignKey(
        "Bill", null=True, blank=True, on_delete=models.SET_NULL, related_name="stock_rows",
    )
    purchase = models.ForeignKey(
        "Purchase", null=True, blank=True, on_delete=models.SET_NULL, related_name="stock_rows",
    )
    note = models.CharField(max_length=200, blank=True)
    erp_reason = models.CharField(
        max_length=10, blank=True, default="", db_index=True,
        help_text="Set on rows mirrored from Orflax ERP stock (prod_in, prod_out, opening…).",
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["product", "created_at"])]

    def __str__(self):
        return f"{self.product.code} {self.qty:+} {self.unit_code} ({self.reason})"

    @property
    def qty(self) -> Decimal:
        from .stock import StockQty

        return StockQty.from_deltas(self.product, self.delta_units, self.delta_kg)

    @property
    def unit_code(self) -> str:
        from .stock import StockQty

        return StockQty.unit_code(self.product)


class EntryBatch(models.Model):
    """Production run: open with a product, PRINT in a loop, close with remainder prompt."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="entry_batches",
    )
    default_units_per_print = models.PositiveSmallIntegerField(default=10)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    station = models.CharField(max_length=40, blank=True)
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        verbose_name_plural = "entry batches"
        constraints = [
            models.UniqueConstraint(
                fields=["station"],
                condition=models.Q(status="open"),
                name="one_open_batch_per_station",
            )
        ]

    def __str__(self):
        return f"Batch #{self.pk} {self.product.code} [{self.status}]"

    @property
    def total_units(self):
        return self.weigh_lines.aggregate(u=models.Sum("units"))["u"] or 0

    @property
    def total_kg(self):
        return self.weigh_lines.aggregate(w=models.Sum("weight_kg"))["w"] or Decimal("0")

    def close(self):
        self.status = self.Status.CLOSED
        self.closed_at = timezone.now()
        self.save(update_fields=["status", "closed_at"])


class WeighLine(models.Model):
    """One PRINT (or one manual entry) inside an entry batch.

    Saving a machine/manual line writes finished-goods stock IN and
    auto-consumes raw materials per the product's BOM.
    """

    batch = models.ForeignKey(EntryBatch, on_delete=models.PROTECT, related_name="weigh_lines")
    units = models.PositiveIntegerField(help_text="Piece count on the scale for this PRINT.")
    weight_kg = models.DecimalField(
        max_digits=10, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))]
    )
    entry_mode = models.CharField(max_length=10, choices=EntryMode.choices, default=EntryMode.MACHINE)
    is_remainder = models.BooleanField(default=False, help_text="Remainder units logged at batch close.")
    manual_reason = models.CharField(max_length=40, blank=True)  # over_100kg / small_lot
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.units}u {self.weight_kg}kg [{self.entry_mode}]"

    def clean(self):
        if self.batch_id and self.batch.status != EntryBatch.Status.OPEN and not self.pk:
            raise ValidationError("Batch is closed; open a new batch to log entries.")
        if (
            self.entry_mode == EntryMode.MACHINE
            and self.weight_kg is not None
            and self.weight_kg > Decimal(str(settings.MACHINE_MAX_WEIGHT_KG))
        ):
            raise ValidationError(
                f"Machine entries are limited to {settings.MACHINE_MAX_WEIGHT_KG} kg; use manual entry."
            )

    @transaction.atomic
    def save(self, *args, **kwargs):
        is_new = self.pk is None
        self.full_clean()
        super().save(*args, **kwargs)
        if is_new:
            self._write_stock()

    def _write_stock(self):
        product = self.batch.product
        StockLedger.objects.create(
            product=product,
            delta_units=Decimal(self.units),
            delta_kg=self.weight_kg,
            reason=StockLedger.Reason.PRODUCTION,
            entry_mode=self.entry_mode,
            weigh_line=self,
            created_by=self.created_by,
        )
        # BOM auto-deduction: consume raw material for the units just produced.
        for bom in product.bom_lines.select_related("raw_material", "raw_material__unit"):
            du, dk = bom.consume_deltas(self.units)
            StockLedger.objects.create(
                product=bom.raw_material,
                delta_units=du,
                delta_kg=dk,
                reason=StockLedger.Reason.RAW_CONSUMPTION,
                entry_mode=self.entry_mode,
                weigh_line=self,
                created_by=self.created_by,
                note=f"BOM for {product.code} × {self.units}",
            )


class ProductionEntry(models.Model):
    """INTAC production voucher: one document, many product lines. Manual stock-in."""

    doc_no = models.PositiveIntegerField(unique=True)
    entry_date = models.DateField(default=timezone.localdate)
    remarks = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-entry_date", "-doc_no"]
        verbose_name = "production entry"
        verbose_name_plural = "production entries"
        indexes = [
            models.Index(fields=["entry_date"], name="prod_entry_date"),
        ]

    def __str__(self):
        return f"Production #{self.doc_no}"

    @classmethod
    def next_doc_no(cls) -> int:
        last = cls.objects.aggregate(m=models.Max("doc_no"))["m"]
        return (last or 0) + 1

    def save(self, *args, **kwargs):
        prev_date = None
        if self.pk:
            prev_date = type(self).objects.filter(pk=self.pk).values_list(
                "entry_date", flat=True,
            ).first()
        if not self.doc_no:
            self.doc_no = self.next_doc_no()
        super().save(*args, **kwargs)
        if prev_date is not None and prev_date != self.entry_date:
            self.align_stock_to_date()

    def align_stock_to_date(self, day=None):
        """Point stock-ledger rows at this voucher's entry_date, not insert time."""
        pks = StockLedger.objects.filter(production_line__entry=self).values_list("pk", flat=True)
        stamp_created_at(pks, day or self.entry_date)

    def reverse_stock(self, user=None):
        for line in self.lines.all():
            line.reverse_stock(user=user or self.created_by)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        self.reverse_stock()
        super().delete(*args, **kwargs)


class ProductionEntryLine(models.Model):
    """One product on a manual production voucher. Posts FG in + BOM consume."""

    entry = models.ForeignKey(ProductionEntry, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="production_lines")
    qty = models.DecimalField(
        max_digits=12, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    remarks = models.CharField(max_length=200, blank=True)
    packing_material = models.ForeignKey(
        "PackingMaterial", null=True, blank=True, on_delete=models.PROTECT,
        related_name="production_lines",
        help_text="Reel on this entry. A record only — the reel stays in the plant.",
    )
    reel_qty = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Number of reels. Does not move the packing ledger.",
    )
    stock_posted = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.product.code} × {self.qty}"

    def _stock_deltas(self):
        from .stock import StockQty

        return StockQty.to_deltas(self.product, self.qty)

    def post_stock(self):
        if self.stock_posted:
            return
        du, dk = self._stock_deltas()
        pks = []
        row = StockLedger.objects.create(
            product=self.product,
            delta_units=du,
            delta_kg=dk,
            reason=StockLedger.Reason.PRODUCTION,
            entry_mode=EntryMode.MANUAL,
            production_line=self,
            note=f"Production #{self.entry.doc_no}",
            created_by=self.entry.created_by,
        )
        pks.append(row.pk)
        for bom in self.product.bom_lines.select_related("raw_material", "raw_material__unit"):
            cdu, cdk = bom.consume_deltas(self.qty)
            row = StockLedger.objects.create(
                product=bom.raw_material,
                delta_units=cdu,
                delta_kg=cdk,
                reason=StockLedger.Reason.RAW_CONSUMPTION,
                entry_mode=EntryMode.MANUAL,
                production_line=self,
                created_by=self.entry.created_by,
                note=f"BOM for {self.product.code} × {self.qty}",
            )
            pks.append(row.pk)
        stamp_created_at(pks, self.entry.entry_date)
        self.stock_posted = True
        type(self).objects.filter(pk=self.pk).update(stock_posted=True)

    def reverse_stock(self, user=None):
        """Remove this line's posted stock rows. Writes nothing in their place.

        A reverse row would stay on the ledger as stock in plus stock out and
        show as cancelled, which adds a phantom pair to the totals.
        """
        del user
        if not self.stock_posted:
            return
        row_ids = list(
            self.ledger_rows.filter(
                reason__in=[
                    StockLedger.Reason.PRODUCTION,
                    StockLedger.Reason.RAW_CONSUMPTION,
                ]
            ).values_list("pk", flat=True)
        )
        self.stock_posted = False
        type(self).objects.filter(pk=self.pk).update(stock_posted=False)
        StockLedger.objects.filter(pk__in=row_ids).delete()

    @transaction.atomic
    def save(self, *args, **kwargs):
        posting = kwargs.pop("post_stock", True)
        was_posted = bool(
            self.pk and type(self).objects.filter(pk=self.pk, stock_posted=True).exists()
        )
        # Any save of a posted line recalculates. A later bill of material, or a
        # qty edit (100 → 50), replaces the old finished-goods and raw rows.
        if posting and was_posted:
            type(self).objects.get(pk=self.pk).reverse_stock()
            self.stock_posted = False
        super().save(*args, **kwargs)
        if posting and not self.stock_posted:
            self.post_stock()

    @transaction.atomic
    def delete(self, *args, **kwargs):
        self.reverse_stock()
        super().delete(*args, **kwargs)


class Dispatch(models.Model):
    """Dispatch slip. Three independent stages:

      1. Make slip → Published + notification (stock not reduced yet)
      2. Gate QR / typed slip no → Gate confirmed (stock out)
      3. Link a bill number → Billed (the invoice itself is entered separately)

    Draft is only for blank-bill stub slips until lines exist.
    """

    STUB_NOTE_PREFIX = "Stub for new bill"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        CANCELLED = "cancelled", "Cancelled"

    class GateConfirm(models.TextChoices):
        QR = "qr", "QR code"
        SLIP_NO = "slip_no", "Typed slip number"
        BILL = "bill", "Auto from bill"

    slip_no = models.CharField(max_length=20, unique=True, blank=True)
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="dispatches")
    transport_name = models.CharField(max_length=120, blank=True, default="")
    vehicle_number = models.CharField(max_length=12, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PUBLISHED)
    qr_token = models.CharField(max_length=36, unique=True, blank=True)
    gated_at = models.DateTimeField(null=True, blank=True)
    gated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="gated_dispatches",
    )
    gate_confirm_method = models.CharField(
        max_length=10, choices=GateConfirm.choices, blank=True, default="",
        help_text="How the gate confirmed this slip (set on first successful gate).",
    )
    notes = models.TextField(blank=True)
    linked_bill = models.ForeignKey(
        "Bill", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="linked_slips",
        help_text="Bill number this slip is billed under. Does not copy slip lines onto the bill.",
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "dispatches"

    def __str__(self):
        return f"Slip {self.slip_no or self.pk} → {self.party.name} [{self.status}]"

    @property
    def owned_bill(self):
        """Sales bill that was built from this slip (OneToOne). Not a number-only link."""
        if not self.pk:
            return None
        try:
            return self.bill
        except Dispatch.bill.RelatedObjectDoesNotExist:
            return None

    @property
    def billing_bill(self):
        """Bill whose number this slip shows. Number link wins over a fetched bill."""
        if self.linked_bill_id:
            return self.linked_bill
        return self.owned_bill

    @property
    def is_billed(self) -> bool:
        if not self.pk:
            return False
        if self.linked_bill_id:
            return True
        return self.owned_bill is not None

    @property
    def billing_label(self) -> str:
        return "Billed" if self.is_billed else "Unbilled"

    @property
    def publish_label(self) -> str:
        return self.get_status_display()

    @property
    def is_editable(self) -> bool:
        """Any non-cancelled slip can be opened for edit from the report/list."""
        return self.status != self.Status.CANCELLED

    @property
    def is_bill_stub(self) -> bool:
        return (self.notes or "").startswith(self.STUB_NOTE_PREFIX)

    @classmethod
    def pending_gate(cls):
        """Published slips waiting for QR / typed slip-no at the gate."""
        return cls.objects.filter(status=cls.Status.PUBLISHED, gated_at__isnull=True)

    @classmethod
    def unbilled_q(cls):
        """No fetched bill and no bill-number link."""
        return models.Q(bill__isnull=True, linked_bill__isnull=True)

    @classmethod
    def pending_bill(cls):
        """Published slips still unbilled (gate and billing are independent)."""
        return cls.objects.filter(cls.unbilled_q(), status=cls.Status.PUBLISHED)

    def save(self, *args, **kwargs):
        self.vehicle_number = normalize_vehicle_number(self.vehicle_number)
        if not self.qr_token:
            import uuid

            self.qr_token = str(uuid.uuid4())
        if not self.slip_no:
            today = timezone.localdate()
            prefix = f"DS{today:%y%m}"
            last = (
                Dispatch.objects.filter(slip_no__startswith=prefix)
                .order_by("-slip_no")
                .values_list("slip_no", flat=True)
                .first()
            )
            seq = int(last[len(prefix):]) + 1 if last else 1
            self.slip_no = f"{prefix}{seq:04d}"
        # Vehicle optional (bill-created slips may have none); validate only when set.
        exclude = ["qr_token", "slip_no"]
        if not self.vehicle_number:
            exclude.append("vehicle_number")
        else:
            vehicle_number_validator(self.vehicle_number)
        self.full_clean(exclude=exclude)
        super().save(*args, **kwargs)

    def align_to_date(self, day):
        """Set slip (and gated stock-ledger) timestamps to *day* at local noon.

        ``auto_now_add`` overwrites on insert, so this uses QuerySet.update.
        """
        when = local_noon(day)
        if not self.pk or when is None:
            return
        fields = {"created_at": when}
        if self.gated_at is not None:
            fields["gated_at"] = when
        type(self).objects.filter(pk=self.pk).update(**fields)
        self.created_at = when
        if self.gated_at is not None:
            self.gated_at = when
            StockLedger.objects.filter(dispatch=self).update(created_at=when)
            from .returnable import align_dispatch_ledger

            align_dispatch_ledger(self, when)

    def clean(self):
        super().clean()
        if self.vehicle_number:
            vehicle_number_validator(self.vehicle_number)

    @staticmethod
    def implied_issue_qty(on_hand, qty) -> Decimal:
        """Finished qty not covered by on-hand (sale of unproduced boxes/kg)."""
        on_hand = Decimal(on_hand or 0)
        qty = Decimal(qty or 0)
        if qty <= 0:
            return Decimal("0")
        if on_hand <= 0:
            return qty
        short = qty - on_hand
        return short if short > 0 else Decimal("0")

    def _post_bom_consumption(self, product, finished_qty, user=None):
        """Explode composition: deduct raw in each raw's own unit."""
        qty = Decimal(finished_qty or 0)
        if qty <= 0:
            return
        for bom in product.bom_lines.select_related("raw_material", "raw_material__unit"):
            du, dk = bom.consume_deltas(qty)
            StockLedger.objects.create(
                product=bom.raw_material,
                delta_units=du,
                delta_kg=dk,
                reason=StockLedger.Reason.RAW_CONSUMPTION,
                entry_mode=EntryMode.MANUAL,
                dispatch=self,
                created_by=user,
                note=f"BOM for {product.code} × {qty}",
            )

    @transaction.atomic
    def gate_scan(self, user=None, confirm_method=""):
        """Mark material dispatched. Idempotent. Stock-out only — billing stays separate.

        Reduces finished stock by each line's qty (that product's unit).
        Raw material is not touched here. A production entry consumes the BOM.
        Negative stock is allowed — over-dispatch is reported under Reports → Stock Reports → Negative Stock.
        """
        locked = type(self).objects.select_for_update().get(pk=self.pk)
        self.gated_at = locked.gated_at
        self.gated_by_id = locked.gated_by_id
        self.gate_confirm_method = locked.gate_confirm_method
        self.status = locked.status
        if self.gated_at is not None:
            return False
        if self.status == self.Status.CANCELLED:
            raise ValidationError("Dispatch is cancelled; cannot gate.")
        if self.status == self.Status.DRAFT:
            raise ValidationError("Slip is not published yet — save the dispatch slip first.")
        from .stock import StockQty

        for line in self.lines.select_related("product", "product__unit"):
            du, dk = StockQty.to_deltas(line.product, line.units)
            if line.weight_kg is not None and not StockQty.is_weight(line.product):
                dk = line.weight_kg
            StockLedger.objects.create(
                product=line.product,
                delta_units=-du,
                delta_kg=-dk,
                reason=StockLedger.Reason.DISPATCH,
                entry_mode=EntryMode.MANUAL,
                dispatch=self,
                created_by=user,
            )
        from .returnable import post_dispatch_issue

        post_dispatch_issue(self, user=user)
        self.gated_at = timezone.now()
        self.gated_by = user
        if confirm_method and confirm_method in self.GateConfirm.values:
            self.gate_confirm_method = confirm_method
        if self.status != self.Status.CANCELLED:
            self.status = self.Status.PUBLISHED
        self.save()
        Booking.fulfill_for_dispatch(self)
        return True

    @transaction.atomic
    def sync_issued_stock(self, user=None, day=None) -> bool:
        """Rewrite each DISPATCH row on this slip to the current line net. Gate must have run."""
        if self.gated_at is None:
            return False
        from collections import defaultdict, deque
        from .stock import StockQty

        q3 = Decimal("0.001")

        def _q(value):
            return Decimal(value or 0).quantize(q3)

        changed = False
        for row in list(
            StockLedger.objects.filter(
                dispatch=self,
                reason=StockLedger.Reason.ADJUSTMENT,
                note__startswith="Align slip ",
            )
        ):
            row.delete()
            changed = True

        rows_by_pid = defaultdict(deque)
        for row in (
            StockLedger.objects.filter(dispatch=self, reason=StockLedger.Reason.DISPATCH)
            .select_related("product", "product__unit")
            .order_by("id")
        ):
            rows_by_pid[row.product_id].append(row)

        for line in self.lines.select_related("product", "product__unit").order_by("id"):
            du, dk = StockQty.to_deltas(line.product, line.units or Decimal("0"))
            du, dk = -du, -dk
            pending = rows_by_pid[line.product_id]
            row = pending.popleft() if pending else None
            if row is None:
                created = StockLedger.objects.create(
                    product=line.product,
                    delta_units=du,
                    delta_kg=dk,
                    reason=StockLedger.Reason.DISPATCH,
                    entry_mode=EntryMode.MANUAL,
                    dispatch=self,
                    created_by=user,
                )
                stamp_created_at([created.pk], day)
                changed = True
                continue
            if _q(row.delta_units) != _q(du) or _q(row.delta_kg) != _q(dk):
                row.delta_units = du
                row.delta_kg = dk
                row.save(update_fields=["delta_units", "delta_kg"])
                changed = True
        for leftover in rows_by_pid.values():
            for row in leftover:
                row.delete()
                changed = True
        return changed

    def ensure_implied_bom(self, user=None) -> bool:
        """Dispatch does not consume raw material. Production entry does."""
        return False

    def mark_billed(self):
        """Billed slips are always published."""
        if self.status == self.Status.CANCELLED:
            raise ValidationError("Cancelled slip cannot be billed.")
        self.status = self.Status.PUBLISHED
        self.save(update_fields=["status"])

    @transaction.atomic
    def cancel(self, user=None, reverse_stock=True):
        """Cancel an unbilled slip. Linked bill must be deleted first.

        If the slip was gated, reverse stock ledger deltas for this dispatch.
        """
        if self.status == self.Status.CANCELLED:
            return False
        if self.owned_bill is not None:
            raise ValidationError(
                "Cannot cancel a billed slip — delete the linked sales bill first."
            )
        if reverse_stock and self.gated_at is not None:
            # Reverse DISPATCH and composition rows for this slip (restore stock).
            for row in StockLedger.objects.filter(
                dispatch=self,
                reason__in=[
                    StockLedger.Reason.DISPATCH,
                    StockLedger.Reason.RAW_CONSUMPTION,
                ],
            ):
                StockLedger.objects.create(
                    product=row.product,
                    delta_units=-row.delta_units,
                    delta_kg=-row.delta_kg,
                    reason=StockLedger.Reason.ADJUSTMENT,
                    entry_mode=EntryMode.MANUAL,
                    dispatch=self,
                    created_by=user,
                    note=f"Cancel slip {self.slip_no}",
                )
            from .returnable import reverse_dispatch_issue

            reverse_dispatch_issue(self, user=user)
        self.status = self.Status.CANCELLED
        self.linked_bill = None
        self.save(update_fields=["status", "linked_bill"])
        Booking.unlink_cancelled_dispatch(self)
        return True


class DispatchLine(models.Model):
    dispatch = models.ForeignKey(Dispatch, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    units = models.DecimalField(max_digits=12, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))])
    weight_kg = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    # Optional; not entered on the dispatch form — used only if converting slip → bill.
    rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)

    def __str__(self):
        return f"{self.product.code} × {self.units}"

    def packing_display(self) -> str:
        from .returnable import format_dispatch_line_packing

        return format_dispatch_line_packing(self)

    def print_rows(self) -> list:
        from .returnable import dispatch_line_print_rows

        return dispatch_line_print_rows(self)


class DispatchPackingLine(models.Model):
    """Entered packing qty and weight on one dispatch line. Weight is a fact, not qty × tare."""

    dispatch_line = models.ForeignKey(
        DispatchLine, on_delete=models.CASCADE, related_name="packing_lines",
    )
    packing_material = models.ForeignKey(
        "PackingMaterial", on_delete=models.PROTECT, related_name="dispatch_lines",
    )
    qty = models.DecimalField(
        max_digits=12, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))],
    )
    actual_weight_kg = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["dispatch_line", "packing_material"],
                name="uniq_dispatch_packing_line_material",
            ),
        ]

    def __str__(self):
        return f"{self.packing_material.code} × {self.qty}"


class GateScanEvent(models.Model):
    """Idempotent gate confirm. One key cannot write stock twice."""

    class Result(models.TextChoices):
        STOCK_REDUCED = "stock_reduced", "Stock reduced"
        ALREADY_GATED = "already_gated", "Already gated"

    idempotency_key = models.CharField(max_length=128, unique=True)
    dispatch = models.ForeignKey(Dispatch, on_delete=models.CASCADE, related_name="gate_scan_events")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="gate_scan_events",
    )
    device_label = models.CharField(max_length=80, blank=True, default="")
    scanned_at = models.DateTimeField()
    result = models.CharField(max_length=20, choices=Result.choices)
    decoder = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.idempotency_key} {self.result}"


class PackingMaterial(models.Model):
    """Returnable packing material: White, Black, Charak, later drums.

    Counted in NOS. Not a sale SKU. Any active material can go on a dispatch line.
    """

    CODE_WHITE = "white"
    CODE_BLACK = "black"
    CODE_CHARAK = "charak"

    DEFAULTS = (
        {"code": CODE_WHITE, "name": "White", "short_label": "W", "sort_order": 10},
        {"code": CODE_BLACK, "name": "Black", "short_label": "B", "sort_order": 20},
        {"code": CODE_CHARAK, "name": "Charak", "short_label": "Charak", "sort_order": 30},
    )

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    short_label = models.CharField(
        max_length=16, blank=True,
        help_text="Print shorthand, e.g. W / B / Charak.",
    )
    size = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="Reel size. Blank on unsized masters such as White / Black / Charak.",
    )
    product = models.ForeignKey(
        "Product", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="opening_reels",
        help_text="Product that owns this size's opening reel count. Set once.",
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    @classmethod
    def choosable(cls):
        """Packing types a voucher can pick. Size buckets are not packing materials."""
        return cls.objects.filter(is_active=True, size__isnull=True).order_by("sort_order", "name")

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().lower()
        if not self.short_label:
            self.short_label = self.name[:8]
        super().save(*args, **kwargs)

    def delete_blockers(self) -> list[str]:
        """Cannot delete while any voucher or ledger row still points here."""
        blockers = []

        def _n(qs, singular, plural=None):
            n = qs.count()
            if n:
                blockers.append(f"{n} {singular if n == 1 else (plural or singular + 's')}.")

        _n(self.transactions.all(), "packing ledger row")
        _n(self.dispatch_lines.all(), "dispatch packing line")
        _n(self.purchase_lines.all(), "purchase line")
        _n(self.bill_packing_rows.all(), "bill packing line")
        _n(self.emptyreturnline_set.all(), "empty-return line")
        _n(self.production_lines.all(), "production entry line")
        return blockers

    def can_delete(self) -> bool:
        return not self.delete_blockers()

    @classmethod
    def ensure_defaults(cls):
        codes = [spec["code"] for spec in cls.DEFAULTS]
        if cls.objects.filter(code__in=codes).exists():
            return
        for spec in cls.DEFAULTS:
            cls.objects.get_or_create(code=spec["code"], defaults=spec)


class PackingTransaction(models.Model):
    """Append-only packing-material movements. party=null is plant; party set is at-customer stock."""

    class TransactionType(models.TextChoices):
        OPENING = "opening", "Opening"
        PURCHASE = "purchase", "Purchase"
        DISPATCH_ISSUE = "dispatch_issue", "Issued with dispatch"
        EMPTY_RETURN = "empty_return", "Empty return"
        ADJUSTMENT = "adjustment", "Adjustment"
        SCRAP = "scrap", "Scrap / lost"

    packing_material = models.ForeignKey(
        PackingMaterial, on_delete=models.PROTECT, related_name="transactions",
    )
    party = models.ForeignKey(
        Party, null=True, blank=True, on_delete=models.PROTECT, related_name="packing_transactions",
        help_text="Blank = plant. Set = packing account at this customer.",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    actual_weight_kg = models.DecimalField(max_digits=12, decimal_places=3)
    transaction_type = models.CharField(max_length=20, choices=TransactionType.choices)
    dispatch = models.ForeignKey(
        Dispatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="packing_transactions",
    )
    empty_return = models.ForeignKey(
        "EmptyReturn", null=True, blank=True, on_delete=models.SET_NULL, related_name="packing_transactions",
    )
    purchase = models.ForeignKey(
        "Purchase", null=True, blank=True, on_delete=models.SET_NULL, related_name="packing_transactions",
    )
    bill = models.ForeignKey(
        "Bill", null=True, blank=True, on_delete=models.SET_NULL, related_name="packing_transactions",
        help_text="Set on credit-note reversals. Dispatch sync ignores these rows.",
    )
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["packing_material", "party"]),
            models.Index(fields=["dispatch"]),
        ]

    def __str__(self):
        loc = self.party.code if self.party_id else "PLANT"
        return f"{self.packing_material.code} {self.quantity:+} @ {loc} ({self.transaction_type})"


class EmptyReturn(models.Model):
    """Customer sends empty packing material back. Not a copper purchase."""

    slip_no = models.CharField(max_length=20, unique=True, blank=True)
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="empty_returns")
    return_date = models.DateField(default=timezone.localdate)
    notes = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-return_date", "-id"]
        indexes = [
            models.Index(fields=["return_date"], name="empty_return_date_idx"),
        ]

    def __str__(self):
        return f"{self.slip_no} ← {self.party.name}"

    def save(self, *args, **kwargs):
        if not self.slip_no:
            today = timezone.localdate()
            prefix = f"ER{today:%y%m}"
            last = (
                type(self).objects.filter(slip_no__startswith=prefix)
                .order_by("-slip_no")
                .values_list("slip_no", flat=True)
                .first()
            )
            seq = int(last[len(prefix):]) + 1 if last else 1
            self.slip_no = f"{prefix}{seq:04d}"
        super().save(*args, **kwargs)

    @property
    def is_posted(self) -> bool:
        return self.pk is not None and self.packing_transactions.exists()

    @transaction.atomic
    def post(self, user=None) -> bool:
        from .returnable import post_empty_return

        return post_empty_return(self, user=user)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        PackingTransaction.objects.filter(empty_return=self).delete()
        super().delete(*args, **kwargs)


class EmptyReturnLine(models.Model):
    empty_return = models.ForeignKey(EmptyReturn, on_delete=models.CASCADE, related_name="lines")
    packaging_type = models.ForeignKey(PackingMaterial, on_delete=models.PROTECT)
    qty = models.DecimalField(
        max_digits=12, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))],
    )
    actual_weight_kg = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))

    def __str__(self):
        return f"{self.packaging_type.code} × {self.qty}"


class InsufficientStock(ValidationError):
    """Booking reserve failed — payload lists per-SKU shortfall."""

    def __init__(self, shortfalls: list):
        self.shortfalls = shortfalls
        codes = ", ".join(s["code"] for s in shortfalls)
        super().__init__(f"Insufficient stock to reserve: {codes}.")


class Booking(models.Model):
    """Standing order: customer sale hold, or supplier purchase order.

    Sale: remaining qty is an overlay on stock (not a StockLedger row).
    Remaining = booked − billed. Confirmed bookings may exceed on-hand;
    the position engine allocates finished goods first, then BomLine.
    Draft creates no overlay. Creating a slip copies remaining lines; the
    hold also releases when that slip is gated.

    Purchase: no stock overlay. Remaining = booked − purchased (incoming).
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CONFIRMED = "confirmed", "Confirmed"
        PARTIAL = "partial", "Partially Fulfilled"
        FULFILLED = "fulfilled", "Fulfilled"
        CANCELLED = "cancelled", "Cancelled"

    class Kind(models.TextChoices):
        SALE = "sale", "Customer (sale)"
        PURCHASE = "purchase", "Supplier (purchase)"

    class Mode(models.TextChoices):
        """Which custom-booking workflow produced this row.

        ``kind`` (sale/purchase) cannot tell Option 1 from Option 2: both are
        sales and are byte-identical when no optional raw-material/processing is
        added. ``mode`` records intent so the form and print views know whether
        to offer/render the optional sections. Legacy rows default to CUST_FG
        (customer) or SUPPLIER (purchase) and render as a plain booking.
        """

        CUST_FG = "cust_fg", "Customer Booking"
        CUST_FULL = "cust_full", "Copper Booking"
        SUPPLIER = "supplier", "Supplier Booking / PO"

    COMMITTED_STATUSES = (Status.CONFIRMED, Status.PARTIAL)

    NO_PREFIX_SALE = "BK"
    NO_PREFIX_PURCHASE = "PO"

    booking_no = models.CharField(max_length=20, unique=True, blank=True)
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="bookings")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.SALE)
    mode = models.CharField(
        max_length=12, choices=Mode.choices, default=Mode.CUST_FG,
        help_text="Custom-booking workflow: which optional sections apply.",
    )
    booking_date = models.DateField(default=timezone.localdate)
    required_date = models.DateField(
        null=True, blank=True, verbose_name="Required delivery date",
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    notes = models.CharField(max_length=200, blank=True)
    dispatch = models.OneToOneField(
        "Dispatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="booking",
    )
    reserved_at = models.DateTimeField(null=True, blank=True)
    fulfilled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    erp_id = models.BigIntegerField(
        null=True, blank=True, unique=True, editable=False,
        help_text="Orflax ERP supplier booking this PO mirrors. The ERP owns qty, rate and date.",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["booking_date"], name="booking_date_idx"),
        ]

    def __str__(self):
        return f"Booking {self.booking_no} → {self.party.name} [{self.kind}/{self.status}]"

    @classmethod
    def series_prefix(cls, kind, day=None) -> str:
        day = day or timezone.localdate()
        head = cls.NO_PREFIX_PURCHASE if kind == cls.Kind.PURCHASE else cls.NO_PREFIX_SALE
        return f"{head}{day:%y%m}"

    @classmethod
    def next_booking_no(cls, kind=None, day=None) -> str:
        """Sale ``BK26090001``, purchase ``PO26090001``. Serial restarts each calendar month."""
        kind = kind or cls.Kind.SALE
        prefix = cls.series_prefix(kind, day)
        max_seq = 0
        for no in cls.objects.filter(booking_no__startswith=prefix).values_list("booking_no", flat=True):
            tail = (no or "")[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        while True:
            candidate = f"{prefix}{seq:04d}"
            if not cls.objects.filter(booking_no=candidate).exists():
                return candidate
            seq += 1

    @property
    def document_title(self) -> str:
        if self.kind == self.Kind.PURCHASE:
            return "Purchase Order"
        return "Booking Order"

    @property
    def id_label(self) -> str:
        if self.kind == self.Kind.PURCHASE:
            return "Order ID"
        return "Booking ID"

    @classmethod
    def kind_for_mode(cls, mode) -> str:
        """Sale for both customer modes; purchase for the supplier mode."""
        return cls.Kind.PURCHASE if mode == cls.Mode.SUPPLIER else cls.Kind.SALE

    @property
    def show_raw_material(self) -> bool:
        """Customer full booking with at least one raw-material row captured."""
        return self.mode == self.Mode.CUST_FULL and self.materials.exists()

    @property
    def processing(self):
        """The single optional processing row, or None when none was added."""
        return self.processings.first()

    @property
    def show_processing(self) -> bool:
        return self.processing is not None

    @property
    def raw_material_cost(self) -> Decimal:
        total = Decimal("0")
        for m in self.materials.all():
            total += m.amount
        return total.quantize(Decimal("0.01"))

    @property
    def processing_cost(self) -> Decimal:
        proc = self.processing
        return proc.cost if proc is not None else Decimal("0")

    @property
    def internal_total_cost(self) -> Decimal:
        """RM cost + processing cost — internal costing basis (sheet only)."""
        return (self.raw_material_cost + self.processing_cost).quantize(Decimal("0.01"))

    @property
    def expected_margin(self) -> Decimal:
        """Selling value − (raw material + processing) cost. Internal only."""
        return (self.grand_total - self.internal_total_cost).quantize(Decimal("0.01"))

    @property
    def grand_total(self) -> Decimal:
        total = Decimal("0")
        for line in self.lines.all():
            total += line.amount
        return total.quantize(Decimal("0.01"))

    def slip_goods(self) -> list:
        """Commercial rows on the slip / list / ledger.

        Finished-product lines win. Materials-only bookings (customer copper
        capture with no FG line) fall back to BookingMaterial so qty, rate and
        amount are not silently zero.
        """
        rows = []
        for ln in self.lines.all():
            rows.append({
                "product": ln.product,
                "qty": ln.qty,
                "rate": ln.booked_rate,
                "booked_rate": ln.booked_rate,
                "amount": ln.amount,
                "unit_cost": ln.unit_cost,
            })
        if rows:
            return rows
        for m in self.materials.all():
            rows.append({
                "product": m.product,
                "qty": m.qty,
                "rate": m.rate,
                "booked_rate": m.rate,
                "amount": m.amount,
                "unit_cost": Decimal("0"),
            })
        return rows

    @property
    def print_qty(self) -> Decimal:
        return sum((row["qty"] for row in self.slip_goods()), Decimal("0"))

    @property
    def product_label(self) -> str:
        rows = self.slip_goods()
        if not rows:
            return ""
        name = rows[0]["product"].name
        extra = len(rows) - 1
        return f"{name} +{extra}" if extra else name

    @property
    def print_total(self) -> Decimal:
        """Slip goods (FG lines, or RM when there are no lines) plus processing."""
        goods = sum((row["amount"] for row in self.slip_goods()), Decimal("0"))
        return (goods + self.processing_cost).quantize(Decimal("0.01"))

    @property
    def print_rate(self):
        """Locked goods rate for the list. One rate stays exact; mixed rates blend."""
        rows = self.slip_goods()
        if not rows:
            return None
        rates = {row["rate"] for row in rows}
        if len(rates) == 1:
            return next(iter(rates))
        qty = self.print_qty
        if not qty:
            return None
        goods = sum((row["amount"] for row in rows), Decimal("0"))
        return (goods / qty).quantize(Decimal("0.01"))

    @property
    def amount_in_words(self) -> str:
        return rupees_in_words(self.print_total)

    def can_edit(self) -> bool:
        return self.status not in (self.Status.FULFILLED, self.Status.CANCELLED)

    def delete_blockers(self) -> list:
        blockers = []
        if self.status == self.Status.FULFILLED:
            blockers.append("Booking is fulfilled.")
        if self.dispatch_id:
            slip = self.dispatch.slip_no if getattr(self, "dispatch", None) else "linked"
            blockers.append(f"Linked dispatch {slip} — cancel the slip first.")
        for ln in self.lines.all():
            if ln.drawn_qty() > 0:
                blockers.append("Qty already billed or purchased against this booking.")
                break
        return blockers

    @classmethod
    def ledger_rows(
        cls, date_from, date_to, *, kind="", party_id=None, product_id=None, status="",
    ):
        """One row per booking line for the booking ledger."""
        qs = (
            BookingLine.objects.filter(booking__booking_date__range=(date_from, date_to))
            .select_related("booking__party", "product__unit")
            .prefetch_related(*prefetch_booking_draws("bill_draws", "purchase_draws"))
            .order_by("booking__booking_date", "booking__booking_no", "id")
        )
        if kind in cls.Kind.values:
            qs = qs.filter(booking__kind=kind)
        if status in cls.Status.values:
            qs = qs.filter(booking__status=status)
        if party_id:
            qs = qs.filter(booking__party_id=party_id)
        if product_id:
            qs = qs.filter(product_id=product_id)
        rows = []
        total_qty = total_drawn = total_remaining = total_amount = Decimal("0")
        line_booking_ids = set()
        for ln in qs[:2000]:
            drawn = ln.drawn_qty()
            remaining = ln.remaining_qty()
            amount = ln.amount
            rows.append({
                "booking": ln.booking,
                "line": ln,
                "drawn": drawn,
                "remaining": remaining,
                "amount": amount,
            })
            line_booking_ids.add(ln.booking_id)
            total_qty += ln.qty
            total_drawn += drawn
            total_remaining += remaining
            total_amount += amount
        mat_qs = (
            BookingMaterial.objects.filter(booking__booking_date__range=(date_from, date_to))
            .exclude(booking_id__in=line_booking_ids)
            .select_related("booking__party", "product__unit")
            .order_by("booking__booking_date", "booking__booking_no", "id")
        )
        if kind in cls.Kind.values:
            mat_qs = mat_qs.filter(booking__kind=kind)
        if status in cls.Status.values:
            mat_qs = mat_qs.filter(booking__status=status)
        if party_id:
            mat_qs = mat_qs.filter(booking__party_id=party_id)
        if product_id:
            mat_qs = mat_qs.filter(product_id=product_id)
        for m in mat_qs[:2000]:
            amount = m.amount
            rows.append({
                "booking": m.booking,
                "line": m,
                "drawn": Decimal("0"),
                "remaining": m.qty,
                "amount": amount,
            })
            total_qty += m.qty
            total_remaining += m.qty
            total_amount += amount
        rows.sort(key=lambda r: (
            r["booking"].booking_date, r["booking"].booking_no, r["line"].pk,
        ))
        return {
            "rows": rows,
            "total_qty": total_qty,
            "total_drawn": total_drawn,
            "total_remaining": total_remaining,
            "total_amount": total_amount.quantize(Decimal("0.01")),
        }

    @classmethod
    def customer_material_balances(
        cls, party_id, product_ids=None, *, exclude_bill_id=None, exclude_booking_id=None,
    ) -> dict:
        """Pooled customer RM qty/rate from the single FIFO walk.

        Every open booking lot enters first, then every invoice draws the
        oldest leftover — same leftovers the ledger and standing picker use.
        ``fifo_rate`` / ``fifo_qty`` are the oldest remaining layer
        (consecutive same-rate lots pooled). ``last_rate`` is the newest
        booking rate.
        """
        from .booking_fifo import material_balances

        return material_balances(
            party_id, product_ids,
            exclude_bill_id=exclude_bill_id,
            exclude_booking_id=exclude_booking_id,
        )

    @classmethod
    def supplier_material_balances(
        cls, party_id, product_ids=None, *,
        exclude_booking_id=None, exclude_purchase_id=None,
    ) -> dict:
        """Pooled supplier PO qty/rate for the purchase-order form.

        Remaining + average stay weighted on open committed lines.
        ``last_rate`` is the newest PO line rate (incl. cancelled).
        ``fifo_rate`` / ``fifo_qty`` are the oldest remaining layer.
        """
        from collections import deque

        wanted = set(product_ids or [])
        lines = BookingLine.objects.filter(
            booking__party_id=party_id,
            booking__kind=cls.Kind.PURCHASE,
        ).exclude(
            booking__status=cls.Status.DRAFT,
        ).select_related("booking", "product", "product__unit").prefetch_related(
            *prefetch_booking_draws("purchase_draws", "bill_draws"),
        ).order_by(
            "booking__booking_date", "booking__created_at", "pk",
        )
        if wanted:
            lines = lines.filter(product_id__in=wanted)
        if exclude_booking_id:
            lines = lines.exclude(booking_id=exclude_booking_id)

        last_rates = {}
        names = {}
        state = {}
        lots = {}
        for row in lines:
            last_rates[row.product_id] = row.booked_rate
            names[row.product_id] = row.product
            if row.booking.status not in cls.COMMITTED_STATUSES:
                continue
            rem = row.remaining_qty(exclude_purchase_id=exclude_purchase_id)
            if rem <= 0:
                continue
            rate = row.booked_rate
            rec = state.setdefault(
                row.product_id, {"qty": Decimal("0"), "value": Decimal("0")},
            )
            rec["qty"] += rem
            rec["value"] += rem * rate
            dq = lots.setdefault(row.product_id, deque())
            if dq and dq[-1][1] == rate:
                dq[-1][0] += rem
            else:
                dq.append([rem, rate])

        zero = Decimal("0")
        out = {}
        for pid in set(state) | wanted | set(last_rates):
            rec = state.get(pid, {"qty": zero, "value": zero})
            if rec["qty"]:
                avg = rec["value"] / rec["qty"]
            elif pid in last_rates:
                avg = last_rates[pid]
            else:
                avg = zero
            product = names.get(pid)
            head = lots.get(pid) or ()
            fifo_qty = head[0][0] if head else zero
            fifo_rate = head[0][1] if head else zero
            out[pid] = {
                "product_id": pid,
                "name": product.name if product else "",
                "code": product.code if product else "",
                "unit": product.unit.code if product and product.unit_id else "",
                "remaining": rec["qty"].quantize(Decimal("0.001")),
                "average_rate": avg.quantize(Decimal("0.01")),
                "last_rate": (
                    last_rates[pid].quantize(Decimal("0.01"))
                    if pid in last_rates else zero
                ),
                "fifo_rate": fifo_rate.quantize(Decimal("0.01")),
                "fifo_qty": fifo_qty.quantize(Decimal("0.001")),
            }
        return out

    def save(self, *args, **kwargs):
        if not self.booking_no:
            self.booking_no = self.next_booking_no(self.kind, self.booking_date)
        super().save(*args, **kwargs)

    @classmethod
    def purchase_drawn_map(cls, product_ids) -> dict:
        """Net qty drawn per product from committed purchase bookings.

        Invoices draw. A debit note against a purchase gives qty back.
        """
        returned = models.Q(
            purchase__doc_type=Purchase.DocType.DEBIT_NOTE,
            purchase__against_purchase_id__isnull=False,
        )
        rows = (
            PurchaseLine.objects.filter(
                booking_line__product_id__in=product_ids,
                booking_line__booking__status__in=cls.COMMITTED_STATUSES,
                booking_line__booking__kind=cls.Kind.PURCHASE,
            )
            .filter(~models.Q(purchase__doc_type__in=Purchase.BOOKING_FREE_TYPES) | returned)
            .values("booking_line__product_id")
            .annotate(q=models.Sum(models.Case(
                models.When(returned, then=-models.F("qty")),
                default=models.F("qty"),
            )))
        )
        return {r["booking_line__product_id"]: r["q"] or Decimal("0") for r in rows}

    @classmethod
    def reserved_qty_map(cls, product_ids) -> dict:
        """Remaining committed *sale* qty per product. Two queries so billed
        draws don't multiply booked qty on the join. May exceed on-hand."""
        pids = list(product_ids)
        if not pids:
            return {}
        booked = {
            r["product_id"]: r["q"] or Decimal("0")
            for r in BookingLine.objects.filter(
                product_id__in=pids,
                booking__status__in=cls.COMMITTED_STATUSES,
                booking__kind=cls.Kind.SALE,
                booking__mode=cls.Mode.CUST_FG,
            ).values("product_id").annotate(q=models.Sum("qty"))
        }
        draw_qs = BillLine.objects.filter(
            booking_line__product_id__in=pids,
            booking_line__booking__status__in=cls.COMMITTED_STATUSES,
            booking_line__booking__kind=cls.Kind.SALE,
            booking_line__booking__mode=cls.Mode.CUST_FG,
        )
        drawn = {
            r["booking_line__product_id"]: r["q"] or Decimal("0")
            for r in draw_qs.exclude(
                bill__doc_type__in=Bill.NOTE_TYPES,
            ).values("booking_line__product_id").annotate(q=models.Sum("units"))
        }
        # A full credit note puts qty back on the booking the invoice drew.
        returned = {
            r["booking_line__product_id"]: r["q"] or Decimal("0")
            for r in draw_qs.filter(
                bill__doc_type=Bill.DocType.CREDIT_NOTE,
                bill__reel_return="full",
            ).values("booking_line__product_id").annotate(q=models.Sum("units"))
        }
        out = {}
        for pid, qty in booked.items():
            rem = qty - drawn.get(pid, Decimal("0")) + returned.get(pid, Decimal("0"))
            if rem > 0:
                out[pid] = rem
        return out

    @classmethod
    def remaining_material_lots(cls, party_id, *, exclude_bill_id=None):
        """FIFO leftover customer RM lots still open after billed usage."""
        from .booking_fifo import remaining_lots

        return remaining_lots(party_id, exclude_bill_id=exclude_bill_id)

    @classmethod
    def standing_for(cls, party_id, kind, *, exclude_bill_id=None, exclude_purchase_id=None):
        """Reserved bookings for this party still having remaining qty."""
        bookings = (
            cls.objects.filter(
                party_id=party_id, kind=kind, status__in=cls.COMMITTED_STATUSES,
            )
            .select_related("party")
            .prefetch_related(
                "lines__product",
                *prefetch_booking_draws("lines__bill_draws", "lines__purchase_draws"),
            )
            .order_by("booking_date", "booking_no")
        )
        rows = []
        by_id = {}
        for booking in bookings:
            lines = []
            for ln in booking.lines.all():
                rem = ln.remaining_qty(
                    exclude_bill_id=exclude_bill_id,
                    exclude_purchase_id=exclude_purchase_id,
                )
                if rem <= 0:
                    continue
                lines.append({
                    "id": ln.pk,
                    "source": "line",
                    "product_id": ln.product_id,
                    "code": ln.product.code,
                    "name": ln.product.name,
                    "qty": ln.qty,
                    "drawn": ln.qty - rem,
                    "remaining": rem,
                    "booked_rate": ln.booked_rate,
                })
            if lines:
                row = {
                    "id": booking.pk,
                    "booking_no": booking.booking_no,
                    "booking_date": booking.booking_date,
                    "mode": booking.mode,
                    "notes": booking.notes,
                    "lines": lines,
                }
                rows.append(row)
                by_id[booking.pk] = row
        if kind == cls.Kind.SALE:
            for lot in cls.remaining_material_lots(
                party_id, exclude_bill_id=exclude_bill_id,
            ):
                rec = by_id.get(lot["booking_id"])
                item = {
                    "id": lot["id"],
                    "source": "material",
                    "product_id": lot["product_id"],
                    "code": lot["code"],
                    "name": lot["name"],
                    "qty": lot["qty"],
                    "drawn": lot["drawn"],
                    "remaining": lot["remaining"],
                    "booked_rate": lot["booked_rate"],
                }
                if rec is None:
                    rec = {
                        "id": lot["booking_id"],
                        "booking_no": lot["booking_no"],
                        "booking_date": lot["booking_date"],
                        "mode": cls.Mode.CUST_FULL,
                        "notes": lot["notes"],
                        "lines": [item],
                    }
                    rows.append(rec)
                    by_id[lot["booking_id"]] = rec
                else:
                    rec["lines"].append(item)
            rows.sort(key=lambda r: (r["booking_date"], r["booking_no"]))
        return rows

    @classmethod
    def extend_targets(cls, party_id, kind, *, exclude_bill_id=None, exclude_purchase_id=None):
        """Booking lines a voucher may grow once its qty runs past the booking:
        the newest line per product, plus every line this voucher already
        draws (even when that booking now reads fulfilled)."""
        base = BookingLine.objects.filter(
            booking__party_id=party_id, booking__kind=kind,
        ).exclude(booking__status__in=(cls.Status.DRAFT, cls.Status.CANCELLED))
        ids = set()
        seen = set()
        newest = base.order_by(
            "-booking__booking_date", "-booking__created_at", "-pk",
        ).values_list("pk", "product_id")
        for pk, pid in newest:
            if pid not in seen:
                seen.add(pid)
                ids.add(pk)
        newest_ids = set(ids)
        if exclude_purchase_id:
            ids.update(base.filter(
                purchase_draws__purchase_id=exclude_purchase_id,
            ).values_list("pk", flat=True))
        if exclude_bill_id:
            ids.update(base.filter(
                bill_draws__bill_id=exclude_bill_id,
            ).values_list("pk", flat=True))
        if not ids:
            return []
        lines = (
            BookingLine.objects.filter(pk__in=ids)
            .select_related("booking", "product")
            .prefetch_related(*prefetch_booking_draws("bill_draws", "purchase_draws"))
        )
        return [
            {
                "id": ln.pk,
                "booking_no": ln.booking.booking_no,
                "product_id": ln.product_id,
                "code": ln.product.code,
                "qty": ln.qty,
                "remaining": ln.remaining_qty(
                    exclude_bill_id=exclude_bill_id,
                    exclude_purchase_id=exclude_purchase_id,
                ),
                "booked_rate": ln.booked_rate,
                "newest": ln.pk in newest_ids,
            }
            for ln in lines
        ]

    @classmethod
    def resolve_extensions(
        cls, *, party, kind, items, agreed, exclude_bill_id=None, exclude_purchase_id=None,
    ):
        """``agreed`` = {booking line id: qty the user agreed to add}. Returns
        {booking line id: qty to add}: never more than agreed, never more than
        this voucher draws past what the line has left."""
        if not agreed:
            return {}
        need = {}
        lines = {}
        for bl, _product, qty in items:
            if not bl or bl.pk not in agreed:
                continue
            try:
                q = Decimal(str(qty or "0"))
            except (InvalidOperation, ValueError, TypeError):
                continue
            if q <= 0:
                continue
            need[bl.pk] = need.get(bl.pk, Decimal("0")) + q
            lines[bl.pk] = bl
        out = {}
        for pk, q in need.items():
            bl = lines[pk]
            if (
                bl.booking.party_id != party.pk or bl.booking.kind != kind
                or bl.booking.status in (cls.Status.DRAFT, cls.Status.CANCELLED)
            ):
                continue
            over = q - bl.remaining_qty(
                exclude_bill_id=exclude_bill_id,
                exclude_purchase_id=exclude_purchase_id,
            )
            add = min(over, agreed[pk]).quantize(Decimal("0.001"))
            if add > 0:
                out[pk] = add
        return out

    @classmethod
    def apply_extensions(cls, extend):
        """Grow booking lines by the agreed qty. Call inside the voucher's transaction."""
        if not extend:
            return
        for pk, add in extend.items():
            BookingLine.objects.filter(pk=pk).update(qty=models.F("qty") + add)
        from . import hot_cache
        hot_cache.bump_booking()

    @classmethod
    def material_need_for_lines(cls, items, party=None, *, exclude_bill_id=None):
        """``items`` = [(product, qty), …] → {raw_product_id: required qty}.

        BOM explode when present. Else, if this customer still has leftover
        booked copper lots, the billed kg is FIFO copper — not the FG SKU.
        """
        need = {}
        lots = None
        if party is not None:
            lots = [
                {"product_id": lot["product_id"], "remaining": lot["remaining"]}
                for lot in cls.remaining_material_lots(
                    party.pk, exclude_bill_id=exclude_bill_id,
                )
            ]

        def _add(pid, add):
            if add > 0:
                need[pid] = need.get(pid, Decimal("0")) + add

        for product, raw_qty in items:
            if not product:
                continue
            try:
                qty = Decimal(str(raw_qty or "0"))
            except (InvalidOperation, ValueError, TypeError):
                qty = None
            if qty is None or qty <= 0:
                continue
            boms = list(product.bom_lines.all())
            if boms:
                for bom in boms:
                    _add(bom.raw_material_id, (qty * bom.qty_per_unit).quantize(Decimal("0.0001")))
                continue
            # No recipe: bare wire draws the customer's copper-rod lots, and a
            # booked material sold as itself draws its own lots. Finished wire
            # and compound are booked as themselves.
            bare = getattr(product, "stage", "") == Product.Stage.BARE
            mine = lots if bare or lots is None else [l for l in lots if l["product_id"] == product.pk]
            if not bare and not mine:
                continue
            left = qty
            if mine:
                for lot in mine:
                    if left <= 0:
                        break
                    take = lot["remaining"] if lot["remaining"] < left else left
                    if take <= 0:
                        continue
                    lot["remaining"] -= take
                    _add(lot["product_id"], take)
                    left -= take
                if left > 0:
                    _add(mine[0]["product_id"], left)
            else:
                _add(product.pk, qty)
        return need

    @classmethod
    def validate_customer_material_cap(cls, party, items, *, exclude_bill_id=None):
        """Invoice may bill more than the leftover booked RM — the excess is a
        spot/open-rate line, priced outside any booking. What it may not do is
        bill against a raw material this customer has never booked at all;
        that is a picked-the-wrong-product signal, not a split case."""
        need = cls.material_need_for_lines(
            items, party=party, exclude_bill_id=exclude_bill_id,
        )
        if not need:
            return
        balances = cls.customer_material_balances(
            party.pk, list(need), exclude_bill_id=exclude_bill_id,
        )
        lots = cls.remaining_material_lots(party.pk, exclude_bill_id=exclude_bill_id)
        lot_pids = {lot["product_id"] for lot in lots}
        for pid, qty in need.items():
            bal = balances.get(pid)
            rem = (bal or {}).get("remaining") or Decimal("0")
            tracked = pid in lot_pids or (bal is not None and (
                rem or bal.get("last_rate") or bal.get("fifo_rate")
            ))
            if not tracked:
                continue
            if rem <= 0:
                raise ValidationError(
                    "No leftover booked raw material. Book new raw material "
                    "before making this bill."
                )

    @classmethod
    def validate_supplier_booking_cap(cls, party, items, *, exclude_purchase_id=None, extend=None):
        """``items`` = [(product, qty), …]. A purchase invoice may not buy a
        material this supplier has purchase bookings for once nothing is left
        open. Qty past the open remaining saves as a spot line, same as a
        sales invoice. Products never booked with this supplier stay free."""
        need = {}
        for product, qty in items:
            if product and qty and qty > 0:
                need[product] = need.get(product, Decimal("0")) + qty
        if not need:
            return
        lines = (
            BookingLine.objects.filter(
                booking__party_id=party.pk, booking__kind=cls.Kind.PURCHASE,
                product__in=need,
            )
            .exclude(booking__status__in=(cls.Status.DRAFT, cls.Status.CANCELLED))
            .select_related("booking")
            .prefetch_related(*prefetch_booking_draws("purchase_draws", "bill_draws"))
        )
        open_qty = {}
        for bl in lines:
            rem = max(Decimal("0"), bl.remaining_qty(exclude_purchase_id=exclude_purchase_id))
            rem += (extend or {}).get(bl.pk, Decimal("0"))
            open_qty[bl.product_id] = open_qty.get(bl.product_id, Decimal("0")) + rem
        for product in need:
            if product.pk not in open_qty:
                continue
            rem = open_qty[product.pk]
            if rem <= 0:
                raise ValidationError(
                    f"{product.code}: no open purchase booking left with this "
                    "supplier. Book a new purchase order first."
                )

    @classmethod
    def validate_draws(
        cls, *, party, kind, items, exclude_bill_id=None, exclude_purchase_id=None, extend=None,
    ):
        """``items`` = [(booking_line, product, qty), …]. ``extend`` = qty each
        booking line grows by on this save. Returns touched booking ids."""
        extend = extend or {}
        needed = {}
        for bl, product, qty in items:
            if not bl:
                continue
            try:
                qty = Decimal(str(qty or "0"))
            except Exception as exc:
                raise ValidationError("Booking draw qty is not a number.") from exc
            if qty <= 0:
                continue
            pid = product.pk if getattr(product, "pk", None) else int(product or 0)
            rec = needed.get(bl.pk)
            if rec:
                rec["qty"] += qty
            else:
                needed[bl.pk] = {"line": bl, "product_id": pid, "qty": qty}
        touched = []
        for rec in needed.values():
            bl = rec["line"]
            if bl.booking.party_id != party.pk:
                raise ValidationError(f"Booking {bl.booking.booking_no} is not for this party.")
            if bl.booking.kind != kind:
                raise ValidationError(f"Booking {bl.booking.booking_no} does not match this voucher.")
            if bl.booking.status == cls.Status.CANCELLED:
                raise ValidationError(f"Booking {bl.booking.booking_no} is cancelled.")
            if bl.booking.status == cls.Status.DRAFT:
                raise ValidationError(f"Booking {bl.booking.booking_no} is still a draft.")
            if bl.product_id != rec["product_id"]:
                raise ValidationError(
                    f"Product does not match standing line on {bl.booking.booking_no}."
                )
            rem = bl.remaining_qty(
                exclude_bill_id=exclude_bill_id,
                exclude_purchase_id=exclude_purchase_id,
            ) + extend.get(bl.pk, Decimal("0"))
            if rec["qty"] > rem:
                q3 = Decimal("0.001")
                raise ValidationError(
                    f"{bl.product.code}: {rec['qty'].quantize(q3)} exceeds remaining "
                    f"{rem.quantize(q3)} on {bl.booking.booking_no}."
                )
            touched.append(bl.booking_id)
        return touched

    @classmethod
    def sale_status_ids_for_party(cls, party_id):
        """Sale bookings whose status a bill can still move."""
        if not party_id:
            return []
        return list(
            cls.objects.filter(party_id=party_id, kind=cls.Kind.SALE)
            .exclude(status__in=(cls.Status.DRAFT, cls.Status.CANCELLED))
            .values_list("pk", flat=True)
        )

    @classmethod
    def refresh_status_ids(cls, booking_ids):
        ids = {i for i in booking_ids if i}
        if not ids:
            return
        now = timezone.now()
        bookings = list(
            cls.objects.filter(pk__in=ids).select_related("dispatch").prefetch_related(
                *prefetch_booking_draws("lines__bill_draws", "lines__purchase_draws"),
            )
        )
        from .booking_fifo import material_position_by_booking

        positions = {}
        for party_id in {b.party_id for b in bookings if b.kind == cls.Kind.SALE}:
            positions.update(material_position_by_booking(party_id))
        for booking in bookings:
            if booking.status in (cls.Status.CANCELLED, cls.Status.DRAFT):
                continue
            leftover = False
            drawn = False
            for ln in booking.lines.all():
                rem = ln.remaining_qty()
                if rem > 0:
                    leftover = True
                if rem < ln.qty:
                    drawn = True
            pos = positions.get(booking.pk) if booking.kind == cls.Kind.SALE else None
            if pos is not None:
                if pos["remaining"] > 0:
                    leftover = True
                if pos["drawn"] > 0:
                    drawn = True
            if leftover:
                gated = booking.dispatch_id and booking.dispatch and booking.dispatch.gated_at
                want = cls.Status.PARTIAL if drawn else cls.Status.CONFIRMED
                if booking.status == cls.Status.FULFILLED and not gated:
                    booking.status = want
                    booking.fulfilled_at = None
                    booking.save(update_fields=["status", "fulfilled_at"])
                elif booking.status in cls.COMMITTED_STATUSES and booking.status != want:
                    booking.status = want
                    booking.save(update_fields=["status"])
            elif booking.status in cls.COMMITTED_STATUSES:
                booking.status = cls.Status.FULFILLED
                booking.fulfilled_at = now
                booking.save(update_fields=["status", "fulfilled_at"])

    @classmethod
    def detach_note_draws(cls):
        """Drop booking links on debit/credit notes and restatus those bookings.

        Notes must not consume a booking. Historical links are cleared once;
        remaining qty already ignores note doc types. A debit note against a
        purchase keeps its link: that is a return onto the booking.
        """
        pur_notes = PurchaseLine.objects.filter(
            booking_line_id__isnull=False,
            purchase__doc_type__in=Purchase.BOOKING_FREE_TYPES,
        ).exclude(
            purchase__doc_type=Purchase.DocType.DEBIT_NOTE,
            purchase__against_purchase_id__isnull=False,
        )
        pur_ids = set(pur_notes.values_list("booking_line__booking_id", flat=True))
        bill_ids = set(
            BillLine.objects.filter(
                booking_line_id__isnull=False,
                bill__doc_type__in=Bill.NOTE_TYPES,
            ).values_list("booking_line__booking_id", flat=True)
        )
        if pur_ids:
            PurchaseLine.objects.filter(pk__in=list(pur_notes.values_list("pk", flat=True))).update(
                booking_line=None,
            )
        if bill_ids:
            BillLine.objects.filter(
                booking_line_id__isnull=False,
                bill__doc_type__in=Bill.NOTE_TYPES,
            ).update(booking_line=None)
        cls.refresh_status_ids(pur_ids | bill_ids)

    @classmethod
    @transaction.atomic
    def create_reserved(
        cls, *, party, lines, user=None, notes="", booking_date=None, kind=None,
        status=None, required_date=None, mode=None, materials=None, processing=None,
    ):
        """Create header + lines. Confirmed sale overlays remaining qty (may exceed stock).

        ``lines`` = [{product_id, qty, rate, rate_calc?}, …].
        ``status`` draft | confirmed (default confirmed). Draft creates no overlay.
        ``mode`` custom-booking workflow; when given it decides ``kind``.
        ``materials`` optional raw-material capture (CUST_FULL only):
        [{product_id, qty, rate}, …]. ``processing`` optional dict
        {description, qty, rate, cost} saved as a single row when truthy.
        """
        if mode is not None:
            if mode not in cls.Mode.values:
                raise ValidationError("Unknown booking mode.")
            kind = cls.kind_for_mode(mode)
        kind = kind or cls.Kind.SALE
        if kind not in cls.Kind.values:
            raise ValidationError("Kind must be sale or purchase.")
        if mode is None:
            mode = cls.Mode.SUPPLIER if kind == cls.Kind.PURCHASE else cls.Mode.CUST_FG
        status = status or cls.Status.CONFIRMED
        if status not in (cls.Status.DRAFT, cls.Status.CONFIRMED):
            raise ValidationError("Status must be draft or confirmed.")
        if kind == cls.Kind.SALE and not party.is_customer:
            raise ValidationError("Customer booking needs a customer (or both) party.")
        if kind == cls.Kind.PURCHASE and not party.is_supplier:
            raise ValidationError("Supplier booking needs a supplier (or both) party.")
        if not lines and not (mode == cls.Mode.CUST_FULL and materials):
            raise ValidationError("Add at least one finished product or raw material line.")
        parsed = []
        needed = {}
        for raw in lines:
            try:
                pid = int(raw.get("product_id") or raw.get("product") or 0)
                qty = Decimal(str(raw.get("qty") or raw.get("units") or "0"))
                rate = Decimal(str(raw.get("rate") or "0"))
            except Exception as exc:
                raise ValidationError("Each line needs product, qty and rate.") from exc
            if pid <= 0 or qty <= 0:
                raise ValidationError("Each line needs a product and qty > 0.")
            calc = raw.get("rate_calc") if isinstance(raw.get("rate_calc"), dict) else {}
            needed[pid] = needed.get(pid, Decimal("0")) + qty
            parsed.append({"product_id": pid, "qty": qty, "rate": rate, "rate_calc": calc})

        pids = list(needed)
        # Lock products only (no select_related — Postgres rejects FOR UPDATE
        # on the nullable side of an outer join). Order pk to avoid deadlocks.
        locked_ids = list(
            Product.objects.select_for_update().filter(pk__in=pids).order_by("pk")
            .values_list("pk", flat=True)
        )
        locked = {
            p.pk: p
            for p in Product.objects.filter(pk__in=locked_ids)
            .select_related("category", "unit")
            .prefetch_related("category__variables", "category__formulas", "rate_values")
        }
        from .costing import booking_quote
        from .rate_engine import build_snapshot

        already = cls.reserved_qty_map(pids) if kind == cls.Kind.SALE else {}
        quotes = {}
        for pid, qty in needed.items():
            product = locked.get(pid)
            if product is None or not product.is_active:
                raise ValidationError(f"Unknown or inactive product id {pid}.")
            quotes[pid] = booking_quote(product, reserved_override=already.get(pid, Decimal("0")))
        cls._check_types(mode, locked.values(), materials)

        now = timezone.now()
        booking = cls(
            party=party,
            kind=kind,
            mode=mode,
            notes=notes or "",
            booking_date=booking_date or timezone.localdate(),
            required_date=required_date,
            status=status,
            reserved_at=now if status == cls.Status.CONFIRMED else None,
            created_by=user,
        )
        booking.save()
        for item in parsed:
            product = locked[item["product_id"]]
            q = quotes[item["product_id"]]
            snap = None
            engine_rate = q.get("rate_engine")
            cat = product.category
            overrides = (item["rate_calc"] or {}).get("inputs") or {}
            if cat is not None:
                snap, ev_rate, _meta = build_snapshot(cat, product=product, overrides=overrides)
                if ev_rate is not None:
                    engine_rate = Decimal(str(ev_rate)).quantize(Decimal("0.01"))
            rate = item["rate"]
            if rate <= 0:
                rate = engine_rate if engine_rate is not None else q["default_rate"]
            BookingLine.objects.create(
                booking=booking,
                product=product,
                qty=item["qty"],
                booked_rate=rate.quantize(Decimal("0.01")),
                default_rate=q["default_rate"],
                unit_cost=q["unit_cost"],
                on_hand=q["on_hand"],
                available=q["available"],
                rate_calc=snap,
                category=cat,
                category_name=cat.name if cat is not None else "",
                goods_type=(cat.goods_type or "") if cat is not None else "",
            )

        # Optional raw-material capture — customer full booking only. Pure
        # commercial capture; never touches the stock overlay.
        if mode == cls.Mode.CUST_FULL and materials:
            for raw in materials:
                try:
                    mpid = int(raw.get("product_id") or raw.get("product") or 0)
                    mqty = Decimal(str(raw.get("qty") or "0"))
                    mrate = Decimal(str(raw.get("rate") or "0"))
                except Exception as exc:
                    raise ValidationError("Each raw-material row needs product and qty.") from exc
                if mpid <= 0 or mqty <= 0:
                    continue  # blank row — skip, do not persist an empty section
                mproduct = Product.objects.filter(pk=mpid, is_active=True).first()
                if mproduct is None:
                    raise ValidationError(f"Unknown or inactive raw material id {mpid}.")
                BookingMaterial.objects.create(
                    booking=booking, product=mproduct,
                    qty=mqty, rate=mrate.quantize(Decimal("0.01")),
                )

        cls._write_processing(booking, processing)
        return booking

    @classmethod
    def _check_types(cls, mode, line_products, materials):
        from . import booking_types

        material_products = []
        if mode == cls.Mode.CUST_FULL and materials:
            ids = [i for i in (_row_pid(m) for m in materials) if i > 0]
            material_products = list(Product.objects.filter(pk__in=ids))
        booking_types.check(mode, list(line_products), material_products)

    @classmethod
    def _write_processing(cls, booking, processing):
        """One optional processing row (drawing / other costs). Presence = printed."""
        booking.processings.all().delete()
        if not processing:
            return
        desc = str(processing.get("description") or "").strip()[:160]
        try:
            pqty = Decimal(str(processing.get("qty") or "0"))
            prate = Decimal(str(processing.get("rate") or "0"))
            pcost = Decimal(str(processing.get("cost") or "0"))
        except Exception as exc:
            raise ValidationError("Processing qty/rate/cost must be numbers.") from exc
        if pcost <= 0 and prate > 0 and pqty > 0:
            pcost = (pqty * prate).quantize(Decimal("0.01"))
        if desc or pcost > 0 or pqty > 0:
            BookingProcessing.objects.create(
                booking=booking, description=desc,
                qty=pqty, rate=prate.quantize(Decimal("0.01")),
                cost=pcost.quantize(Decimal("0.01")),
            )

    @transaction.atomic
    def update_reserved(
        self, *, party, lines, notes="", booking_date=None, required_date=None,
        materials=None, processing=None,
    ):
        """Replace header, lines and processing on an editable booking."""
        if not self.can_edit():
            raise ValidationError("This booking cannot be edited.")
        if self.kind == self.Kind.SALE and not party.is_customer:
            raise ValidationError("Customer booking needs a customer (or both) party.")
        if self.kind == self.Kind.PURCHASE and not party.is_supplier:
            raise ValidationError("Supplier booking needs a supplier (or both) party.")
        if not lines and not (self.mode == self.Mode.CUST_FULL and materials):
            raise ValidationError("Add at least one finished product or raw material line.")
        parsed = []
        needed = {}
        for raw in lines:
            try:
                pid = int(raw.get("product_id") or raw.get("product") or 0)
                qty = Decimal(str(raw.get("qty") or raw.get("units") or "0"))
                rate = Decimal(str(raw.get("rate") or "0"))
            except Exception as exc:
                raise ValidationError("Each line needs product, qty and rate.") from exc
            if pid <= 0 or qty <= 0:
                raise ValidationError("Each line needs a product and qty > 0.")
            calc = raw.get("rate_calc") if isinstance(raw.get("rate_calc"), dict) else {}
            needed[pid] = needed.get(pid, Decimal("0")) + qty
            parsed.append({"product_id": pid, "qty": qty, "rate": rate, "rate_calc": calc})

        existing = list(self.lines.select_related("product").prefetch_related(
            *prefetch_booking_draws("bill_draws", "purchase_draws"),
        ))
        drawn_map = {ln.product_id: ln.drawn_qty() for ln in existing}
        any_drawn = any(q > 0 for q in drawn_map.values())
        if any_drawn:
            new_pids = {item["product_id"] for item in parsed}
            if new_pids != set(drawn_map):
                raise ValidationError("Cannot add or remove products after qty is billed or purchased.")
            for item in parsed:
                drawn = drawn_map.get(item["product_id"], Decimal("0"))
                if item["qty"] < drawn:
                    raise ValidationError("Qty cannot go below billed / purchased qty.")

        pids = list(needed)
        locked_ids = list(
            Product.objects.select_for_update().filter(pk__in=pids).order_by("pk")
            .values_list("pk", flat=True)
        )
        locked = {
            p.pk: p
            for p in Product.objects.filter(pk__in=locked_ids)
            .select_related("category", "unit")
            .prefetch_related("category__variables", "category__formulas", "rate_values")
        }
        from .costing import booking_quote
        from .rate_engine import build_snapshot

        already = type(self).reserved_qty_map(pids) if self.kind == self.Kind.SALE else {}
        quotes = {}
        for pid, qty in needed.items():
            product = locked.get(pid)
            if product is None or not product.is_active:
                raise ValidationError(f"Unknown or inactive product id {pid}.")
            quotes[pid] = booking_quote(product, reserved_override=already.get(pid, Decimal("0")))
        had_lines = {ln.product_id for ln in existing}
        had_materials = set(self.materials.values_list("product_id", flat=True))
        type(self)._check_types(
            self.mode,
            [p for p in locked.values() if p.pk not in had_lines],
            [m for m in materials or [] if _row_pid(m) not in had_materials],
        )

        self.party = party
        if booking_date:
            self.booking_date = booking_date
        self.required_date = required_date
        self.notes = notes or ""
        self.save(update_fields=["party", "booking_date", "required_date", "notes"])

        def _rate_for(item, product, q):
            engine_rate = q.get("rate_engine")
            cat = product.category
            overrides = (item["rate_calc"] or {}).get("inputs") or {}
            snap = None
            if cat is not None:
                snap, ev_rate, _meta = build_snapshot(cat, product=product, overrides=overrides)
                if ev_rate is not None:
                    engine_rate = Decimal(str(ev_rate)).quantize(Decimal("0.01"))
            rate = item["rate"]
            if rate <= 0:
                rate = engine_rate if engine_rate is not None else q["default_rate"]
            return rate.quantize(Decimal("0.01")), snap, cat

        if any_drawn:
            by_pid = {ln.product_id: ln for ln in existing}
            for item in parsed:
                product = locked[item["product_id"]]
                q = quotes[item["product_id"]]
                rate, snap, cat = _rate_for(item, product, q)
                ln = by_pid[item["product_id"]]
                ln.qty = item["qty"]
                ln.booked_rate = rate
                ln.default_rate = q["default_rate"]
                ln.unit_cost = q["unit_cost"]
                ln.on_hand = q["on_hand"]
                ln.available = q["available"]
                ln.rate_calc = snap
                ln.category = cat
                ln.category_name = cat.name if cat is not None else ""
                ln.goods_type = (cat.goods_type or "") if cat is not None else ""
                ln.save()
        else:
            self.lines.all().delete()
            for item in parsed:
                product = locked[item["product_id"]]
                q = quotes[item["product_id"]]
                rate, snap, cat = _rate_for(item, product, q)
                BookingLine.objects.create(
                    booking=self,
                    product=product,
                    qty=item["qty"],
                    booked_rate=rate,
                    default_rate=q["default_rate"],
                    unit_cost=q["unit_cost"],
                    on_hand=q["on_hand"],
                    available=q["available"],
                    rate_calc=snap,
                    category=cat,
                    category_name=cat.name if cat is not None else "",
                    goods_type=(cat.goods_type or "") if cat is not None else "",
                )
        if self.mode == self.Mode.CUST_FULL:
            self.materials.all().delete()
            for raw in materials or []:
                try:
                    mpid = int(raw.get("product_id") or raw.get("product") or 0)
                    mqty = Decimal(str(raw.get("qty") or "0"))
                    mrate = Decimal(str(raw.get("rate") or "0"))
                except Exception as exc:
                    raise ValidationError("Each raw-material row needs product and qty.") from exc
                if mpid <= 0 or mqty <= 0:
                    continue
                mproduct = Product.objects.filter(pk=mpid, is_active=True).first()
                if mproduct is None:
                    raise ValidationError(f"Unknown or inactive raw material id {mpid}.")
                BookingMaterial.objects.create(
                    booking=self, product=mproduct, qty=mqty,
                    rate=mrate.quantize(Decimal("0.01")),
                )
        type(self)._write_processing(self, processing)
        return self

    @classmethod
    def fulfill_for_dispatch(cls, dispatch):
        cls.objects.filter(dispatch=dispatch, status__in=cls.COMMITTED_STATUSES).update(
            status=cls.Status.FULFILLED, fulfilled_at=timezone.now(),
        )

    @classmethod
    def unlink_cancelled_dispatch(cls, dispatch):
        """Slip cancelled before/after gate: committed bookings keep the hold, lose the slip."""
        cls.objects.filter(dispatch=dispatch, status__in=cls.COMMITTED_STATUSES).update(dispatch=None)

    @transaction.atomic
    def confirm(self):
        if self.status in self.COMMITTED_STATUSES:
            return False
        if self.status != self.Status.DRAFT:
            raise ValidationError(f"Cannot confirm a {self.status} booking.")
        self.status = self.Status.CONFIRMED
        self.reserved_at = timezone.now()
        self.save(update_fields=["status", "reserved_at"])
        return True

    @transaction.atomic
    def cancel_booking(self):
        if self.status == self.Status.CANCELLED:
            return False
        if self.status == self.Status.FULFILLED:
            raise ValidationError("Fulfilled booking cannot be cancelled.")
        self.dispatch = None
        self.status = self.Status.CANCELLED
        self.save(update_fields=["status", "dispatch"])
        return True

    @transaction.atomic
    def to_dispatch(self, user=None) -> "Dispatch":
        if self.kind != self.Kind.SALE or self.mode != self.Mode.CUST_FG:
            raise ValidationError("Only a finished-good customer booking can become a dispatch slip.")
        if self.status not in self.COMMITTED_STATUSES:
            raise ValidationError("Only a confirmed booking can become a dispatch slip.")
        if self.dispatch_id:
            return self.dispatch
        dispatch = Dispatch(
            party=self.party,
            notes=f"From booking {self.booking_no}",
            created_by=user or self.created_by,
        )
        dispatch.save()
        for line in self.lines.select_related("product").prefetch_related(
            *prefetch_booking_draws("bill_draws", "purchase_draws"),
        ):
            units = line.remaining_qty().quantize(Decimal("0.01"))
            if units < Decimal("0.01"):
                continue
            DispatchLine.objects.create(
                dispatch=dispatch, product=line.product, units=units,
            )
        if not dispatch.lines.exists():
            dispatch.delete()
            raise ValidationError("Nothing left to dispatch — remaining qty is 0.")
        self.dispatch = dispatch
        self.save(update_fields=["dispatch"])
        return dispatch


def _row_pid(raw) -> int:
    try:
        return int(raw.get("product_id") or raw.get("product") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


def prefetch_booking_draws(*lookups):
    """Prefetch voucher lines with parent doc type so note draws can be skipped."""
    from django.db.models import Prefetch

    out = []
    for lookup in lookups:
        if lookup.endswith("purchase_draws"):
            qs = PurchaseLine.objects.select_related("purchase")
        elif lookup.endswith("bill_draws"):
            qs = BillLine.objects.select_related("bill")
        else:
            raise ValueError(lookup)
        out.append(Prefetch(lookup, queryset=qs))
    return out


class BookingLine(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="booking_lines")
    qty = models.DecimalField(
        max_digits=12, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))],
    )
    booked_rate = models.DecimalField(
        max_digits=12, decimal_places=2,
        help_text="Rate locked on the booking (raw/BOM cost, overridable).",
    )
    default_rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal("0"))
    on_hand = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    available = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    category = models.ForeignKey(
        "ProductCategory", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="booking_lines",
    )
    category_name = models.CharField(max_length=80, blank=True)
    goods_type = models.CharField(max_length=20, blank=True)
    rate_calc = models.JSONField(
        null=True, blank=True,
        help_text="Rate-engine snapshot at booking time. Same shape as BillLine.rate_calc.",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.product.code} × {self.qty} @ {self.booked_rate}"

    def drawn_qty(self, *, exclude_bill_id=None, exclude_purchase_id=None) -> Decimal:
        """Qty already drawn from this booking line (sale bills + purchases).

        Empty credit notes and loose debit notes are not draws. A full credit
        note, or a debit note against a purchase, gives its qty back, so
        remaining rises. Sums the prefetched
        ``bill_draws``/``purchase_draws`` collections in
        Python. When a queryset prefetches these relations the sum is a cache hit
        (0 queries); otherwise ``.all()`` issues one query per relation — same cost
        as the old aggregates, but never defeats the prefetch cache. Draws per line
        are bounded (a few bills/purchases), so Python summation is safe.
        Parent doc type comes from ``select_related`` on the prefetch when present,
        else one lookup for the uncached parents on this line.
        """
        bill_draws = [
            d for d in self.bill_draws.all()
            if not (exclude_bill_id and d.bill_id == exclude_bill_id)
        ]
        pur_draws = [
            d for d in self.purchase_draws.all()
            if not (exclude_purchase_id and d.purchase_id == exclude_purchase_id)
        ]
        bill_types = {}
        bill_reels = {}
        pur_types = {}
        missing_bills = {
            d.bill_id for d in bill_draws
            if d.bill_id and "bill" not in d._state.fields_cache
        }
        missing_purs = {
            d.purchase_id for d in pur_draws
            if d.purchase_id and "purchase" not in d._state.fields_cache
        }
        if missing_bills:
            for pk, doc, reel in Bill.objects.filter(pk__in=missing_bills).values_list(
                "pk", "doc_type", "reel_return",
            ):
                bill_types[pk] = doc
                bill_reels[pk] = reel
        if missing_purs:
            for pk, doc, against in Purchase.objects.filter(pk__in=missing_purs).values_list(
                "pk", "doc_type", "against_purchase_id",
            ):
                pur_types[pk] = (doc, against)

        def bill_doc(draw):
            parent = draw._state.fields_cache.get("bill")
            if parent is not None:
                return parent.doc_type, parent.reel_return or ""
            return bill_types.get(draw.bill_id), bill_reels.get(draw.bill_id, "")

        def pur_doc(draw):
            parent = draw._state.fields_cache.get("purchase")
            if parent is not None:
                return parent.doc_type, parent.against_purchase_id
            return pur_types.get(draw.purchase_id, (None, None))

        sold = Decimal("0")
        for draw in bill_draws:
            doc, reel = bill_doc(draw)
            units = draw.units or Decimal("0")
            if doc == Bill.DocType.CREDIT_NOTE and reel == "full":
                sold -= units
            elif doc not in Bill.NOTE_TYPES:
                sold += units
        bought = Decimal("0")
        for draw in pur_draws:
            doc, against = pur_doc(draw)
            qty = draw.qty or Decimal("0")
            if doc == Purchase.DocType.DEBIT_NOTE and against:
                bought -= qty
            elif doc not in Purchase.BOOKING_FREE_TYPES:
                bought += qty
        return sold + bought

    def remaining_qty(self, **kwargs) -> Decimal:
        rem = self.qty - self.drawn_qty(**kwargs)
        return rem if rem > 0 else Decimal("0")

    @property
    def amount(self) -> Decimal:
        return (self.qty * self.booked_rate).quantize(Decimal("0.01"))


class BookingMaterial(models.Model):
    """Optional raw-material capture on a *customer* full booking (Option 1).

    This is commercial capture, NOT a stock overlay. It deliberately lives
    outside ``BookingLine`` so the position engine (which counts sale lines as
    committed demand) never mistakes a captured raw material for a sale of that
    raw material. Row existence = "raw material was added"; an empty related set
    means the optional section is hidden and never printed.
    """

    booking = models.ForeignKey(
        Booking, on_delete=models.CASCADE, related_name="materials",
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="booking_materials",
    )
    qty = models.DecimalField(
        max_digits=12, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.product.code} × {self.qty} @ {self.rate}"

    @property
    def amount(self) -> Decimal:
        return (self.qty * self.rate).quantize(Decimal("0.01"))

    @property
    def booked_rate(self) -> Decimal:
        return self.rate


class BookingProcessing(models.Model):
    """Optional processing block on a booking (customer full or supplier).

    At most one row per booking (``add_processing`` toggle). Its existence — not
    a 0-vs-NULL value — is the unambiguous "processing was added" signal that
    drives conditional print/UI.
    """

    booking = models.ForeignKey(
        Booking, on_delete=models.CASCADE, related_name="processings",
    )
    description = models.CharField(max_length=160, blank=True)
    qty = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))
    rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["id"]
        verbose_name_plural = "booking processing"

    def __str__(self):
        return f"Processing {self.description or '(unnamed)'} = {self.cost}"


class BankAccount(models.Model):
    """Company bank A/c master — used on Receipt/Payment Cash|Bank deposit side.

    `name` = Account label the user gives (e.g. "Main Current").
    `code` = immutable unique key BNK000001… (like Party.code).
    """

    code = models.CharField(
        max_length=20, unique=True, blank=True, default="",
        help_text="Unique immutable code. Auto BNK000001 — never changed after create.",
    )
    name = models.CharField(
        max_length=80,
        help_text="Account label you choose (shown in Cash/Bank dropdown).",
    )
    bank_name = models.CharField(max_length=80, blank=True, default="", help_text="Bank name, e.g. Canara Bank.")
    branch = models.CharField(max_length=120, blank=True, default="")
    account_no = models.CharField(max_length=40, blank=True, default="")
    ifsc = models.CharField(max_length=20, blank=True, default="")
    account_type = models.CharField(
        max_length=20, blank=True, default="",
        help_text="e.g. Current / Savings.",
    )
    holder_name = models.CharField(max_length=120, blank=True, default="")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Bank account"
        verbose_name_plural = "Bank accounts"

    def __str__(self):
        return f"{self.name} ({self.code})" if self.code else self.name

    @property
    def display_label(self) -> str:
        bits = [self.name]
        if self.bank_name and self.bank_name != self.name:
            bits.append(self.bank_name)
        if self.account_no:
            bits.append(f"…{self.account_no[-4:]}" if len(self.account_no) > 4 else self.account_no)
        return " · ".join(bits)

    @classmethod
    def next_code(cls) -> str:
        prefix = "BNK"
        last = (
            cls.objects.filter(code__startswith=prefix)
            .order_by("-code")
            .values_list("code", flat=True)
            .first()
        )
        seq = int(last[len(prefix):]) + 1 if last and last[len(prefix):].isdigit() else 1
        return f"{prefix}{seq:06d}"

    def ensure_code(self):
        if self.code:
            return
        self.code = self.next_code()

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip()
        self.bank_name = (self.bank_name or "").strip()
        self.branch = (self.branch or "").strip()
        self.account_no = (self.account_no or "").strip()
        self.ifsc = (self.ifsc or "").strip().upper()
        self.account_type = (self.account_type or "").strip()
        self.holder_name = (self.holder_name or "").strip()
        creating = self.pk is None
        if creating or not self.code:
            self.ensure_code()
        elif self.pk:
            # Code immutable after create
            old = type(self).objects.filter(pk=self.pk).values_list("code", flat=True).first()
            if old:
                self.code = old
        super().save(*args, **kwargs)

    def delete_blockers(self):
        blockers = []
        n = self.vouchers.count()
        if n:
            blockers.append(f"Used on {n} receipt/payment voucher(s).")
        return blockers

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ("Main Canara", "CANARA BANK", "Current"),
            ("Main SBI", "SBI", "Current"),
            ("Main HDFC", "HDFC BANK", "Current"),
        ]
        for i, (label, bank, atype) in enumerate(defaults, start=1):
            if cls.objects.filter(bank_name=bank).exists() or cls.objects.filter(name=label).exists():
                continue
            # Migrate old rows that only had name=bank
            old = cls.objects.filter(name=bank).first()
            if old:
                if not old.bank_name:
                    old.bank_name = bank
                if not old.name or old.name == bank:
                    old.name = label
                if not old.account_type:
                    old.account_type = atype
                old.sort_order = i * 10
                old.save()
                continue
            cls.objects.create(
                name=label,
                bank_name=bank,
                account_type=atype,
                is_active=True,
                sort_order=i * 10,
            )


class PartyVoucher(models.Model):
    """Receipt (money in) or Payment (money out). INTAC-style multi-line + bill adjust."""

    class Type(models.TextChoices):
        RECEIPT = "receipt", "Receipt"
        PAYMENT = "payment", "Payment"

    class Mode(models.TextChoices):
        CASH = "cash", "Cash"
        CHEQUE = "cheque", "CHQ NO."
        UPI = "upi", "UPI"
        NEFT = "neft", "NEFT/RTGS"

    class Deposit(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank"

    voucher_type = models.CharField(max_length=8, choices=Type.choices)
    voucher_no = models.CharField(max_length=20, unique=True, blank=True)
    party = models.ForeignKey(
        Party, null=True, blank=True, on_delete=models.PROTECT, related_name="vouchers",
        help_text="Primary party (first party line). Null if only ledger lines.",
    )
    voucher_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    deposit = models.CharField(max_length=8, choices=Deposit.choices, default=Deposit.CASH)
    bank = models.ForeignKey(
        BankAccount, null=True, blank=True, on_delete=models.PROTECT, related_name="vouchers",
    )
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.CASH)
    reference = models.CharField(max_length=60, blank=True, help_text="Cheque no / UTR / UPI ref.")
    against = models.CharField(max_length=120, blank=True, help_text="Bill numbers this settles, e.g. 25-26/0376.")
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-voucher_date", "-id"]
        indexes = [
            models.Index(fields=["voucher_date"], name="voucher_date_idx"),
        ]

    def __str__(self):
        who = self.party.name if self.party_id else (self.note or self.voucher_no or "voucher")
        if self.pk and not self.party_id:
            who = self.display_account
        return f"{self.get_voucher_type_display()} {self.voucher_no} {who} ₹{self.amount}"

    @property
    def display_account(self) -> str:
        if self.pk:
            line = self.lines.select_related("party", "ledger_account").first()
            if line:
                return line.account_label
        if self.party_id:
            return self.party.name
        return self.note or "(no account)"

    def sync_mode_from_deposit(self):
        if self.deposit == self.Deposit.CASH:
            self.mode = self.Mode.CASH
            self.bank = None
        elif self.reference.strip():
            self.mode = self.Mode.CHEQUE
        elif self.mode == self.Mode.CASH:
            self.mode = self.Mode.NEFT

    def save(self, *args, **kwargs):
        self.sync_mode_from_deposit()
        if not self.voucher_no:
            prefix = "RCT" if self.voucher_type == self.Type.RECEIPT else "PMT"
            today = timezone.localdate()
            series = f"{prefix}{today:%y%m}"
            last = (
                PartyVoucher.objects.filter(voucher_no__startswith=series)
                .order_by("-voucher_no").values_list("voucher_no", flat=True).first()
            )
            seq = int(last[len(series):]) + 1 if last else 1
            self.voucher_no = f"{series}{seq:04d}"
        super().save(*args, **kwargs)

    @classmethod
    def cash_balance(cls) -> Decimal:
        """Cash book: opening cash in hand + cash receipts − cash payments from its date."""
        from django.db.models import Sum

        company = CompanyProfile.get()
        cash = cls.objects.filter(deposit=cls.Deposit.CASH)
        if company.cash_opening_date:
            cash = cash.filter(voucher_date__gte=company.cash_opening_date)
        r = cash.filter(voucher_type=cls.Type.RECEIPT).aggregate(s=Sum("amount"))["s"] or Decimal("0")
        p = cash.filter(voucher_type=cls.Type.PAYMENT).aggregate(s=Sum("amount"))["s"] or Decimal("0")
        return (company.cash_opening_balance + r - p).quantize(Decimal("0.01"))


class PartyVoucherLine(models.Model):
    """One Account / Amount / Narration row on a receipt or payment."""

    voucher = models.ForeignKey(PartyVoucher, on_delete=models.CASCADE, related_name="lines")
    party = models.ForeignKey(
        Party, null=True, blank=True, on_delete=models.PROTECT, related_name="voucher_lines",
    )
    ledger_account = models.ForeignKey(
        "PurchaseAccount", null=True, blank=True, on_delete=models.PROTECT,
        related_name="voucher_lines",
        help_text="Default ledger option (reuses PUR A/c names from INTAC).",
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    narration = models.CharField(max_length=200, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def clean(self):
        if bool(self.party_id) == bool(self.ledger_account_id):
            raise ValidationError("Line needs exactly one of party or ledger account.")

    @property
    def account_label(self) -> str:
        if self.party_id:
            return self.party.name
        if self.ledger_account_id:
            return self.ledger_account.name
        return ""

    def __str__(self):
        return f"{self.account_label} ₹{self.amount}"


class PartyVoucherBillAdjust(models.Model):
    """Bill-wise adjustment on a receipt (INTAC: Bill No / Due / Adjust / Through).

    Manual rows are what the user typed (or INTAC accrp). Whatever money is left
    is spread oldest-first by ``core.auto_adjust`` as ``is_auto`` rows.
    Can point at a sales Bill, a Purchase, or the party opening balance.
    """

    voucher = models.ForeignKey(PartyVoucher, on_delete=models.CASCADE, related_name="bill_adjusts")
    bill = models.ForeignKey(
        "Bill", null=True, blank=True, on_delete=models.SET_NULL, related_name="voucher_adjusts",
    )
    purchase = models.ForeignKey(
        "Purchase", null=True, blank=True, on_delete=models.SET_NULL, related_name="voucher_adjusts",
    )
    bill_no = models.CharField(max_length=40)
    bill_date = models.DateField(null=True, blank=True)
    bill_amt = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    due_amt = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    adjust_amt = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    through = models.CharField(max_length=40, blank=True)
    is_auto = models.BooleanField(
        default=False,
        help_text="FIFO auto-allocation; rebuilt whenever the party's bills or money change.",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.bill_no} adj ₹{self.adjust_amt}"


class PurchaseAccount(models.Model):
    """PUR A/c master — GST purchase ledger used on purchase vouchers.

    Name unique. GST % may be 0. Region: local / interstate / na.
    Tax type is GST for now (kept as a field so more types can be added later).
    """

    class TaxType(models.TextChoices):
        GST = "gst", "GST"

    class Region(models.TextChoices):
        LOCAL = "local", "Local"
        INTERSTATE = "interstate", "Interstate"
        NA = "na", "N/A"

    name = models.CharField(max_length=80, unique=True)
    tax_type = models.CharField(
        max_length=10, choices=TaxType.choices, default=TaxType.GST,
    )
    region = models.CharField(
        max_length=12, choices=Region.choices, default=Region.NA,
    )
    gst_percent = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"),
        help_text="May be 0. Copied onto the purchase voucher; editable there too.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "Purchase account (PUR A/c)"
        verbose_name_plural = "Purchase accounts (PUR A/c)"

    def __str__(self):
        return self.name

    def clean(self):
        self.name = (self.name or "").strip()
        if not self.name:
            raise ValidationError({"name": "Name is required and must be unique."})

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip()
        super().save(*args, **kwargs)

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            # name, region, gst%, sort
            ("GST PURCHASE LOCAL 18%", "local", Decimal("18"), 10),
            ("18% INTERSTATE PURCHASE", "interstate", Decimal("18"), 20),
            ("12% LOCAL GST PURCHASE", "local", Decimal("12"), 30),
            ("12% INTERSTATE PURCHASE", "interstate", Decimal("12"), 40),
            ("LOCAL GST 5%", "local", Decimal("5"), 50),
            ("5% INTERSTATE PURCHASE", "interstate", Decimal("5"), 60),
            ("GST 28% PURCHASE AC", "local", Decimal("28"), 70),
            ("INTERSTATE PURCHASE 28%", "interstate", Decimal("28"), 80),
            ("CENTRAL SALES", "na", Decimal("0"), 90),
            ("PURCHASE (NO GST)", "na", Decimal("0"), 100),
        ]
        sync_defaults(cls, "name", {
            name: {
                "tax_type": cls.TaxType.GST,
                "region": region,
                "gst_percent": pct,
                "is_active": True,
                "sort_order": order,
            }
            for name, region, pct, order in defaults
        })


class PurchaseChargeAccount(models.Model):
    """Master for Purchase 'Other Charges' (F9) — freight, GST ledgers, loading, etc."""

    class BeforeAfter(models.TextChoices):
        BEFORE = "before", "Before Tax"
        AFTER = "after", "After Tax"

    class AddLess(models.TextChoices):
        ADD = "add", "Add"
        LESS = "less", "Less"

    class EinvTreatment(models.TextChoices):
        OTH_CHRG = "oth_chrg", "Other charge (no GST)"
        SERVICE_ITEM = "service_item", "Taxable service — becomes an invoice line"

    name = models.CharField(max_length=80, unique=True)
    percent = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))
    before_after = models.CharField(
        max_length=10, choices=BeforeAfter.choices, default=BeforeAfter.BEFORE,
    )
    add_less = models.CharField(max_length=10, choices=AddLess.choices, default=AddLess.ADD)
    is_tax = models.BooleanField(
        default=False,
        help_text="If true, amount feeds Tax in Purchase Details (not O.Chg).",
    )
    einv_treatment = models.CharField(
        max_length=14, choices=EinvTreatment.choices, default=EinvTreatment.OTH_CHRG,
        verbose_name="On an e-invoice",
        help_text="A taxable charge cannot ride along as 'other charge' — it goes out as its own line.",
    )
    einv_hsn = models.CharField(
        max_length=10, blank=True, verbose_name="Service HSN / SAC",
        help_text="Needed when the charge goes out as its own line, e.g. 996511 for road transport.",
    )
    einv_gst_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("0"), verbose_name="Charge GST %",
        help_text="GST rate on the charge itself when it goes out as its own line.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    expense_kind = models.CharField(
        max_length=20, blank=True, default="",
        choices=[
            ("", "Auto (from name)"),
            ("freight", "Freight"),
            ("other_purchase", "Other purchase expense"),
            ("skip", "Not an expense (tax / skip)"),
        ],
        help_text="How this charge appears on the Expense Ledger. Tax rows should be skip.",
    )

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    @classmethod
    def ensure_defaults(cls):
        defaults = [
            ("Freight Inward", Decimal("0"), "before", "add", False, 10, "freight"),
            ("Loading / Unloading", Decimal("0"), "before", "add", False, 20, "other_purchase"),
            ("18% LOCAL PURCHASE (CGST+SGST)", Decimal("18"), "before", "add", True, 30, "skip"),
            ("18% INTERSTATE PURCHASE (IGST)", Decimal("18"), "before", "add", True, 40, "skip"),
            ("12% LOCAL PURCHASE (CGST+SGST)", Decimal("12"), "before", "add", True, 50, "skip"),
            ("12% INTERSTATE PURCHASE (IGST)", Decimal("12"), "before", "add", True, 60, "skip"),
            ("5% LOCAL PURCHASE (CGST+SGST)", Decimal("5"), "before", "add", True, 70, "skip"),
            ("5% INTERSTATE PURCHASE (IGST)", Decimal("5"), "before", "add", True, 80, "skip"),
            ("Round Off Adj.", Decimal("0"), "after", "add", False, 90, "other_purchase"),
        ]
        sync_defaults(cls, "name", {
            name: {
                "percent": pct,
                "before_after": ba,
                "add_less": al,
                "is_tax": is_tax,
                "is_active": True,
                "sort_order": order,
                "expense_kind": ekind,
            }
            for name, pct, ba, al, is_tax, order, ekind in defaults
        })


class Purchase(models.Model):
    """INTAC-style purchase voucher family — invoice, service, debit notes, challan.

    Stock and supplier ledger are gated by ``doc_type`` (see STOCK_* / DEBIT_*).
    Purchase challan matches Delivery Note: persisted document, no payable,
    no stock on save (sales stock leaves at gate scan; there is no inbound gate).
    Existing invoices keep ``INV`` and the PUR{yymm} number series.
    """

    class DocType(models.TextChoices):
        INVOICE = "INV", "Purchase invoice"
        SERVICE = "SVC", "Service charges purchase"
        DEBIT_NOTE = "DBN", "Debit note"
        DEBIT_NO_INV = "DBX", "Debit note (no stock)"
        CHALLAN = "CHL", "Purchase challan"
        JOURNAL_CREDIT = "JCN", "Journal credit note"

    DEBIT_TYPES = (DocType.DEBIT_NOTE, DocType.DEBIT_NO_INV)
    # Stock and party ledgers only. Never draw, restore, or settle a booking.
    BOOKING_FREE_TYPES = DEBIT_TYPES + (DocType.JOURNAL_CREDIT,)
    AMOUNT_ONLY_TYPES = (DocType.SERVICE, DocType.DEBIT_NO_INV, DocType.JOURNAL_CREDIT)
    STOCK_IN_TYPES = (DocType.INVOICE,)
    STOCK_OUT_TYPES = (DocType.DEBIT_NOTE,)
    NON_PAYABLE_TYPES = (DocType.CHALLAN,) + DEBIT_TYPES
    NUMBER_PREFIX = {
        DocType.INVOICE: "PUR",
        DocType.SERVICE: "PSV",
        DocType.DEBIT_NOTE: "PDN",
        DocType.DEBIT_NO_INV: "PDX",
        DocType.CHALLAN: "PCH",
        DocType.JOURNAL_CREDIT: "PJC",
    }

    purchase_no = models.CharField(max_length=20, unique=True, blank=True)
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="purchases")
    purchase_date = models.DateField(default=timezone.localdate)
    supplier_bill_no = models.CharField(max_length=40, blank=True, verbose_name="Invoice #")
    purchase_account = models.ForeignKey(
        PurchaseAccount, null=True, blank=True, on_delete=models.PROTECT,
        related_name="purchases", verbose_name="PUR A/c",
    )
    gst_percent = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"),
        help_text="Copied from PUR A/c; editable on the voucher. Drives Tax.",
    )
    doc_type = models.CharField(
        max_length=3, choices=DocType.choices, default=DocType.INVOICE, db_index=True,
        verbose_name="Document",
    )
    declared_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="Amount",
        help_text="Header amount for service / financial-only debit and journal notes.",
    )
    print_with_rate = models.BooleanField(default=False, verbose_name="Print Challan with Rate")
    against_purchase = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT,
        related_name="debit_notes", verbose_name="Against purchase",
        help_text="Original purchase a debit note is raised against.",
    )
    is_cash = models.BooleanField(default=False, verbose_name="Cash Purch.")
    has_orders = models.BooleanField(default=False, verbose_name="Orders")
    has_challans = models.BooleanField(default=False, verbose_name="Challans")

    # Purchase Details panel (INTAC)
    description_of_goods = models.CharField(max_length=200, blank=True)
    gr_no = models.CharField(max_length=40, blank=True, verbose_name="G.R #")
    gr_date = models.DateField(null=True, blank=True)
    order_no = models.CharField(max_length=40, blank=True)
    order_date = models.DateField(null=True, blank=True)
    challan_no = models.CharField(max_length=40, blank=True)
    challan_date = models.DateField(null=True, blank=True)
    transport = models.CharField(max_length=120, blank=True)
    banker = models.CharField(max_length=120, blank=True)
    salesman = models.CharField(max_length=80, blank=True)
    due_date = models.DateField(null=True, blank=True)
    detail_notes = models.TextField(blank=True, verbose_name="Description")
    commission = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    # Totals (Purchase Details summary)
    sub_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        help_text="Purchase Amt — sum of line amounts after discount.",
    )
    other_charges_bt = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="O.Chg.B.T",
    )
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    other_charges_at = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="O.Chg.A.T",
    )
    round_off = models.BooleanField(default=False)
    round_off_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    grand_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="Bill Amt.",
    )
    notes = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-purchase_date", "-id"]
        indexes = [
            models.Index(fields=["doc_type", "-purchase_date", "-id"], name="pur_type_date_recent"),
        ]

    def __str__(self):
        return f"{self.voucher_title} {self.purchase_no} ← {self.party.name}"

    @property
    def is_debit(self) -> bool:
        return self.doc_type in self.DEBIT_TYPES

    @property
    def ignores_booking_ledger(self) -> bool:
        return self.doc_type in self.BOOKING_FREE_TYPES

    @property
    def is_amount_only(self) -> bool:
        return self.doc_type in self.AMOUNT_ONLY_TYPES

    @property
    def is_challan(self) -> bool:
        return self.doc_type == self.DocType.CHALLAN

    @property
    def hits_ledger(self) -> bool:
        return self.doc_type not in (self.DocType.CHALLAN,)

    @property
    def posts_stock(self) -> bool:
        return self.doc_type in self.STOCK_IN_TYPES or self.doc_type in self.STOCK_OUT_TYPES

    @property
    def posts_stock_in(self) -> bool:
        return self.doc_type in self.STOCK_IN_TYPES

    @property
    def posts_stock_out(self) -> bool:
        return self.doc_type in self.STOCK_OUT_TYPES

    @property
    def voucher_kind(self) -> str:
        return {
            self.DocType.INVOICE: "invoice",
            self.DocType.SERVICE: "service",
            self.DocType.DEBIT_NOTE: "debit",
            self.DocType.DEBIT_NO_INV: "debit_no_inv",
            self.DocType.CHALLAN: "challan",
            self.DocType.JOURNAL_CREDIT: "journal_credit",
        }.get(self.doc_type, "invoice")

    @property
    def voucher_title(self) -> str:
        return {
            self.DocType.INVOICE: "Purchase Invoice",
            self.DocType.SERVICE: "Service Charges Purchase",
            self.DocType.DEBIT_NOTE: "Debit Note",
            self.DocType.DEBIT_NO_INV: "Debit Note Without Inventory",
            self.DocType.CHALLAN: "Purchase Challan",
            self.DocType.JOURNAL_CREDIT: "Journal Credit Note",
        }.get(self.doc_type, "Purchase Invoice")

    @property
    def ledger_particular(self) -> str:
        return f"{self.voucher_title} {self.purchase_no}"

    @property
    def ledger_account_label(self) -> str:
        if self.purchase_account_id:
            return self.purchase_account.name
        return {
            self.DocType.SERVICE: "Expense",
            self.DocType.DEBIT_NOTE: "Purchase Return",
            self.DocType.DEBIT_NO_INV: "Purchase Return",
            self.DocType.JOURNAL_CREDIT: "Purchase",
        }.get(self.doc_type, "Purchase")

    @property
    def number_label(self) -> str:
        if self.doc_type in self.DEBIT_TYPES:
            return "Debit Note #"
        if self.is_challan:
            return "Purchase Challan #"
        return "Invoice #"

    @classmethod
    def kind_to_doc_type(cls, kind: str) -> str:
        return {
            "invoice": cls.DocType.INVOICE,
            "service": cls.DocType.SERVICE,
            "debit": cls.DocType.DEBIT_NOTE,
            "debit_no_inv": cls.DocType.DEBIT_NO_INV,
            "challan": cls.DocType.CHALLAN,
            "journal_credit": cls.DocType.JOURNAL_CREDIT,
        }.get(kind or "invoice", cls.DocType.INVOICE)

    @classmethod
    def signed_expr(cls, field: str):
        from django.db.models import Case, DecimalField, F, Value, When

        return Case(
            When(doc_type__in=cls.DEBIT_TYPES, then=-F(field)),
            When(doc_type=cls.DocType.CHALLAN, then=Value(Decimal("0"))),
            default=F(field),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )

    def save(self, *args, **kwargs):
        prev_date = None
        if self.pk:
            prev_date = type(self).objects.filter(pk=self.pk).values_list(
                "purchase_date", flat=True,
            ).first()
        if not self.purchase_no:
            today = timezone.localdate()
            prefix = self.NUMBER_PREFIX.get(self.doc_type, "PUR")
            series = f"{prefix}{today:%y%m}"
            last = (
                Purchase.objects.filter(purchase_no__startswith=series)
                .order_by("-purchase_no").values_list("purchase_no", flat=True).first()
            )
            seq = int(last[len(series):]) + 1 if last else 1
            self.purchase_no = f"{series}{seq:04d}"
        super().save(*args, **kwargs)
        if prev_date is not None and prev_date != self.purchase_date:
            self.align_stock_to_date()

    def align_stock_to_date(self, day=None):
        """Point stock rows at this voucher date, not the original insert stamp."""
        pks = StockLedger.objects.filter(purchase=self).values_list("pk", flat=True)
        stamp_created_at(pks, day or self.purchase_date)

    def recompute_totals(self, tax_override=None):
        """Recalc Purchase Amt / O.Chg / Taxable / Tax / Bill Amt.

        Tax primary source = taxable × gst_percent (from PUR A/c, editable on voucher).
        tax_override: keep a manually typed Tax amount (still editable in UI).
        Other-charge rows marked is_tax add on top; line gst_percent also adds.
        """
        purchase_amt = Decimal("0")
        line_tax = Decimal("0")
        lines = list(self.lines.all())
        for line in lines:
            purchase_amt += line.amount
            line_tax += (line.amount * (line.gst_percent or Decimal("0")) / Decimal("100"))
        if not lines and self.is_amount_only:
            purchase_amt = self.declared_amount or Decimal("0")

        o_bt = Decimal("0")
        o_at = Decimal("0")
        charges = list(self.charges.select_related("charge_account"))

        for ch in charges:
            if ch.is_tax_line:
                continue
            if ch.before_after == PurchaseChargeAccount.BeforeAfter.BEFORE:
                o_bt += ch.signed_amount
            else:
                o_at += ch.signed_amount

        taxable = (purchase_amt + o_bt).quantize(Decimal("0.01"))

        # PUR A/c GST % → main tax on taxable
        acct_tax = (
            taxable * (self.gst_percent or Decimal("0")) / Decimal("100")
        ).quantize(Decimal("0.01"))

        tax_from_charges = Decimal("0")
        for ch in charges:
            if not ch.is_tax_line:
                continue
            amt = ch.amount or Decimal("0")
            if amt == 0 and (ch.percent or 0) > 0:
                amt = (taxable * ch.percent / Decimal("100")).quantize(Decimal("0.01"))
                type(ch).objects.filter(pk=ch.pk).update(amount=amt)
                ch.amount = amt
            signed = amt if ch.add_less == PurchaseChargeAccount.AddLess.ADD else -amt
            tax_from_charges += signed

        if tax_override is not None:
            tax = Decimal(tax_override).quantize(Decimal("0.01"))
        else:
            tax = (acct_tax + line_tax + tax_from_charges).quantize(Decimal("0.01"))

        bill = (taxable + tax + o_at).quantize(Decimal("0.01"))
        round_amt = Decimal("0")
        if self.round_off:
            rounded = bill.quantize(Decimal("1"))
            round_amt = (rounded - bill).quantize(Decimal("0.01"))
            bill = rounded

        self.sub_total = purchase_amt.quantize(Decimal("0.01"))
        self.other_charges_bt = o_bt.quantize(Decimal("0.01"))
        self.taxable = taxable
        self.tax_amount = tax
        self.other_charges_at = o_at.quantize(Decimal("0.01"))
        self.round_off_amount = round_amt
        self.grand_total = bill
        self.save(update_fields=[
            "sub_total", "other_charges_bt", "taxable", "tax_amount",
            "other_charges_at", "round_off_amount", "grand_total", "gst_percent",
        ])
        from .expense import sync_purchase_expenses
        sync_purchase_expenses(self)

    @transaction.atomic
    def reverse_stock(self, user=None):
        """Append opposite stock rows for every posted line (edit/delete)."""
        for line in self.lines.all():
            line.reverse_stock(user=user or self.created_by)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        booking_ids = []
        if not self.ignores_booking_ledger or self.doc_type == self.DocType.DEBIT_NOTE:
            booking_ids = list(
                self.lines.filter(booking_line_id__isnull=False)
                .values_list("booking_line__booking_id", flat=True)
            )
        from .expense import cancel_purchase_expenses
        cancel_purchase_expenses(self)
        self.reverse_stock()
        super().delete(*args, **kwargs)
        Booking.refresh_status_ids(booking_ids)

    def allocate_open_bookings(self, skip_line_ids=()):
        """Draw unlinked invoice lines from this supplier's open purchase bookings.

        Same rule as a sales invoice: oldest leftover first. The form stamps
        ``booking_line`` when the line is added; this still links a bill saved
        without that stamp. Qty past every open lot stays unlinked.
        ``skip_line_ids`` = lines the user explicitly set to "no booking".
        """
        if self.doc_type != self.DocType.INVOICE:
            return []
        pending = list(
            self.lines.filter(product__isnull=False, booking_line__isnull=True)
            .exclude(pk__in=list(skip_line_ids or ()))
            .order_by("id")
        )
        if not pending:
            return []
        booking_lines = list(
            BookingLine.objects.filter(
                booking__party_id=self.party_id,
                booking__kind=Booking.Kind.PURCHASE,
                booking__status__in=Booking.COMMITTED_STATUSES,
                product_id__in={ln.product_id for ln in pending},
            )
            .prefetch_related("purchase_draws", "bill_draws")
            .order_by("booking__booking_date", "booking__created_at", "pk")
        )
        remaining = {
            bl.pk: bl.remaining_qty(exclude_purchase_id=self.pk) for bl in booking_lines
        }
        by_product = {}
        for bl in booking_lines:
            by_product.setdefault(bl.product_id, []).append(bl)

        return self._spread_onto_lots(pending, by_product, remaining)

    def link_return_bookings(self):
        """Put a debit note's qty back on the booking lots its original purchase drew.

        Mirrors a full sales credit note. Each lot takes back at most what the
        original purchase drew from it, less earlier debit notes against that
        purchase. Qty past that stays unlinked: plain stock-out, booking
        untouched. Returns booking ids touched before and after.
        """
        linked = self.lines.filter(booking_line_id__isnull=False)
        touched = list(linked.values_list("booking_line__booking_id", flat=True))
        linked.update(booking_line=None)
        if self.doc_type != self.DocType.DEBIT_NOTE or not self.against_purchase_id:
            return touched
        pending = list(self.lines.filter(product__isnull=False).order_by("id"))
        originals = (
            PurchaseLine.objects.filter(
                purchase_id=self.against_purchase_id, booking_line_id__isnull=False,
            )
            .select_related("booking_line")
            .order_by("id")
        )
        remaining = {}
        by_product = {}
        for ol in originals:
            bl = ol.booking_line
            if bl.pk not in remaining:
                remaining[bl.pk] = Decimal("0")
                by_product.setdefault(bl.product_id, []).append(bl)
            remaining[bl.pk] += ol.qty or Decimal("0")
        prior = (
            PurchaseLine.objects.filter(
                purchase__against_purchase_id=self.against_purchase_id,
                purchase__doc_type=self.DocType.DEBIT_NOTE,
                booking_line_id__isnull=False,
            )
            .exclude(purchase_id=self.pk)
            .values("booking_line_id")
            .annotate(q=models.Sum("qty"))
        )
        for row in prior:
            if row["booking_line_id"] in remaining:
                remaining[row["booking_line_id"]] -= row["q"] or Decimal("0")
        return touched + self._spread_onto_lots(pending, by_product, remaining)

    def _spread_onto_lots(self, pending, by_product, remaining):
        """Link each line to lots in order, splitting it across them.

        ``remaining`` maps booking line pk -> qty that lot can still take and is
        decremented. Qty past every lot is split off as an unlinked line.
        """
        touched = []
        q3 = Decimal("0.001")
        for line in pending:
            lots = [
                bl for bl in by_product.get(line.product_id, [])
                if remaining.get(bl.pk, Decimal("0")) > 0
            ]
            if not lots:
                continue
            left = line.qty
            weight_total = line.actual_weight_kg or Decimal("0")
            qty_total = line.qty or Decimal("0")
            weight_used = Decimal("0")
            placed = False
            for bl in lots:
                if left <= 0:
                    break
                avail = remaining[bl.pk]
                take = avail if avail < left else left
                if take <= 0:
                    continue
                w = (weight_total * take / qty_total).quantize(q3) if qty_total else Decimal("0")
                if not placed and take == line.qty:
                    PurchaseLine.objects.filter(pk=line.pk).update(booking_line_id=bl.pk)
                    placed = True
                elif not placed:
                    line.qty = take
                    line.actual_weight_kg = w
                    line.booking_line = bl
                    line.rate_calc = None
                    line.save()
                    placed = True
                else:
                    PurchaseLine.objects.create(
                        purchase=self,
                        product_id=line.product_id,
                        qty=take,
                        actual_weight_kg=w,
                        rate=line.rate,
                        discount_percent=line.discount_percent,
                        description=line.description,
                        hsn_code=line.hsn_code,
                        gst_percent=line.gst_percent,
                        booking_line=bl,
                    )
                remaining[bl.pk] = avail - take
                left -= take
                weight_used += w
                touched.append(bl.booking_id)
            if placed and left > 0:
                rest_w = weight_total - weight_used
                if rest_w < 0:
                    rest_w = Decimal("0")
                PurchaseLine.objects.create(
                    purchase=self,
                    product_id=line.product_id,
                    qty=left,
                    actual_weight_kg=rest_w.quantize(q3),
                    rate=line.rate,
                    discount_percent=line.discount_percent,
                    description=line.description,
                    hsn_code=line.hsn_code,
                    gst_percent=line.gst_percent,
                )
        return touched


class PurchaseLine(models.Model):
    purchase = models.ForeignKey(Purchase, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.PROTECT)
    packing_material = models.ForeignKey(
        PackingMaterial, null=True, blank=True, on_delete=models.PROTECT,
        related_name="purchase_lines",
    )
    qty = models.DecimalField(
        max_digits=12, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    actual_weight_kg = models.DecimalField(
        max_digits=12, decimal_places=3, default=Decimal("0"),
    )
    rate = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    discount_percent = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    description = models.CharField(max_length=200, blank=True)
    hsn_code = models.CharField(max_length=10, blank=True)
    gst_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))
    stock_posted = models.BooleanField(default=False)
    booking_line = models.ForeignKey(
        "BookingLine", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="purchase_draws",
    )
    # Same snapshot shape as BillLine.rate_calc. Optional: only posted when
    # the voucher used the category rate panel. Purchase does not write
    # product-scope values back to the master (buy rate ≠ sale rate).
    rate_calc = models.JSONField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(product__isnull=True)
                    | models.Q(packing_material__isnull=True)
                ),
                name="purchaseline_product_xor_packing",
            ),
        ]

    @property
    def amount(self) -> Decimal:
        gross = self.qty * self.rate
        disc = (self.discount_percent or Decimal("0")) / Decimal("100")
        return (gross * (Decimal("1") - disc)).quantize(Decimal("0.01"))

    def __str__(self):
        if self.packing_material_id:
            code = self.packing_material.code
        elif self.product_id:
            code = self.product.code
        else:
            code = self.description or "line"
        return f"{code} × {self.qty}"

    def clean(self):
        super().clean()
        if self.product_id and self.packing_material_id:
            raise ValidationError("Set product or packing material, not both.")

    def _stock_deltas(self):
        """Map qty into units and/or kg based on product unit."""
        from .stock import StockQty

        return StockQty.to_deltas(self.product, self.qty)

    def _packing_signed(self):
        qty = self.qty
        weight = self.actual_weight_kg or Decimal("0")
        if self.purchase.posts_stock_out:
            qty, weight = -qty, -weight
        return qty, weight

    def post_stock(self):
        if self.stock_posted:
            return
        purchase = self.purchase
        if not purchase.posts_stock:
            return
        if self.packing_material_id:
            qty, weight = self._packing_signed()
            PackingTransaction.objects.create(
                packing_material_id=self.packing_material_id,
                party=None,
                quantity=qty,
                actual_weight_kg=weight,
                transaction_type=PackingTransaction.TransactionType.PURCHASE,
                purchase=purchase,
                created_by=purchase.created_by,
                note=f"{purchase.voucher_title} {purchase.purchase_no}",
            )
            self.stock_posted = True
            type(self).objects.filter(pk=self.pk).update(stock_posted=True)
            return
        if not self.product_id:
            return
        du, dk = self._stock_deltas()
        if purchase.posts_stock_out:
            du, dk = -du, -dk
            reason = StockLedger.Reason.PURCHASE_RETURN
            note = f"Debit note {purchase.purchase_no}"
        else:
            reason = StockLedger.Reason.RAW_PURCHASE
            note = f"{purchase.voucher_title} {purchase.purchase_no}"
        row = StockLedger.objects.create(
            product=self.product,
            delta_units=du,
            delta_kg=dk,
            reason=reason,
            entry_mode=EntryMode.MANUAL,
            purchase=purchase,
            note=note,
            created_by=purchase.created_by,
        )
        stamp_created_at([row.pk], purchase.purchase_date)
        self.stock_posted = True
        type(self).objects.filter(pk=self.pk).update(stock_posted=True)

    def reverse_stock(self, user=None):
        if not self.stock_posted:
            return
        purchase = self.purchase
        if self.packing_material_id:
            qty, weight = self._packing_signed()
            PackingTransaction.objects.create(
                packing_material_id=self.packing_material_id,
                party=None,
                quantity=-qty,
                actual_weight_kg=-weight,
                transaction_type=PackingTransaction.TransactionType.ADJUSTMENT,
                purchase=purchase,
                created_by=user or purchase.created_by,
                note=f"Reverse {purchase.voucher_title} {purchase.purchase_no}",
            )
            self.stock_posted = False
            type(self).objects.filter(pk=self.pk).update(stock_posted=False)
            return
        if not self.product_id:
            return
        du, dk = self._stock_deltas()
        if purchase.posts_stock_out:
            du, dk = -du, -dk
        adj = StockLedger.objects.create(
            product=self.product,
            delta_units=-du,
            delta_kg=-dk,
            reason=StockLedger.Reason.ADJUSTMENT,
            entry_mode=EntryMode.MANUAL,
            purchase=purchase,
            note=f"Reverse {purchase.voucher_title} {purchase.purchase_no}",
            created_by=user or purchase.created_by,
        )
        stamp_created_at([adj.pk], purchase.purchase_date)
        self.stock_posted = False
        type(self).objects.filter(pk=self.pk).update(stock_posted=False)

    def _clear_booking_link_if_note(self):
        if not self.booking_line_id or not self.purchase_id:
            return
        parent = self._state.fields_cache.get("purchase")
        if parent is not None and parent.pk == self.purchase_id:
            doc = parent.doc_type
        else:
            doc = Purchase.objects.filter(pk=self.purchase_id).values_list(
                "doc_type", flat=True,
            ).first()
        if doc in Purchase.BOOKING_FREE_TYPES:
            # A debit note against a purchase returns qty onto the lot that
            # purchase drew. Every other note stays unlinked.
            if doc == Purchase.DocType.DEBIT_NOTE:
                parent = self._state.fields_cache.get("purchase")
                if parent is not None and parent.pk == self.purchase_id:
                    against = parent.against_purchase_id
                else:
                    against = Purchase.objects.filter(pk=self.purchase_id).values_list(
                        "against_purchase_id", flat=True,
                    ).first()
                if against:
                    return
            self.booking_line = None

    @transaction.atomic
    def save(self, *args, **kwargs):
        posting = kwargs.pop("post_stock", True)
        self._clear_booking_link_if_note()
        if not self.hsn_code and self.product_id:
            self.hsn_code = self.product.hsn_code or ""
        if (self.rate_calc or {}).get("inputs") is not None:
            from .rate_engine import snapshot_bill_line

            snapshot_bill_line(self, write_back=False)
        was_posted = False
        old_product_id = old_packing_id = old_qty = old_weight = None
        if self.pk:
            prev = type(self).objects.filter(pk=self.pk).values(
                "stock_posted", "product_id", "packing_material_id", "qty",
                "actual_weight_kg",
            ).first()
            if prev:
                was_posted = prev["stock_posted"]
                old_product_id = prev["product_id"]
                old_packing_id = prev["packing_material_id"]
                old_qty = prev["qty"]
                old_weight = prev["actual_weight_kg"]
        changed = (
            old_product_id != self.product_id
            or old_packing_id != self.packing_material_id
            or old_qty != self.qty
            or old_weight != self.actual_weight_kg
        )
        if was_posted and changed:
            # reverse using old values
            old = type(self).objects.get(pk=self.pk)
            old.reverse_stock()
            self.stock_posted = False
        super().save(*args, **kwargs)
        if posting and not self.stock_posted:
            self.post_stock()
        from .costing import record_from_purchase_line

        record_from_purchase_line(self)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        self.reverse_stock()
        super().delete(*args, **kwargs)


class RawMaterialPrice(models.Model):
    """Append-oriented purchase-price history for weighted average cost.

    Purchase voucher lines upsert their own row (source of truth for that buy).
    Manual / market rows have no purchase_line and are never updated in place.
    """

    class Source(models.TextChoices):
        PURCHASE = "purchase", "Purchase"
        MARKET = "market", "Market"
        OPENING = "opening", "Opening"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="price_history")
    effective_from = models.DateField(db_index=True)
    qty = models.DecimalField(
        max_digits=12, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
        help_text="Quantity bought (or assumed) at this rate — required for weighted average.",
    )
    rate = models.DecimalField(max_digits=12, decimal_places=4)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.PURCHASE)
    purchase_line = models.OneToOneField(
        "PurchaseLine", null=True, blank=True, on_delete=models.CASCADE,
        related_name="price_row",
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_from", "-id"]
        indexes = [models.Index(fields=["product", "effective_from"])]

    def __str__(self):
        return f"{self.product.code} @ {self.rate} from {self.effective_from}"


class PurchaseChargeLine(models.Model):
    """Other charge / tax row on a purchase voucher."""

    purchase = models.ForeignKey(Purchase, on_delete=models.CASCADE, related_name="charges")
    charge_account = models.ForeignKey(
        PurchaseChargeAccount, on_delete=models.PROTECT, related_name="purchase_lines",
    )
    percent = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))
    before_after = models.CharField(
        max_length=10,
        choices=PurchaseChargeAccount.BeforeAfter.choices,
        default=PurchaseChargeAccount.BeforeAfter.BEFORE,
    )
    add_less = models.CharField(
        max_length=10,
        choices=PurchaseChargeAccount.AddLess.choices,
        default=PurchaseChargeAccount.AddLess.ADD,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    is_tax_line = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.charge_account.name} {self.amount}"

    @property
    def signed_amount(self) -> Decimal:
        amt = self.amount or Decimal("0")
        return amt if self.add_less == PurchaseChargeAccount.AddLess.ADD else -amt

    def save(self, *args, **kwargs):
        if self.charge_account_id and not self.pk:
            acct = self.charge_account
            if not self.percent:
                self.percent = acct.percent
            if not self.before_after:
                self.before_after = acct.before_after
            if not self.add_less:
                self.add_less = acct.add_less
            self.is_tax_line = acct.is_tax
        elif self.charge_account_id:
            self.is_tax_line = self.charge_account.is_tax
        super().save(*args, **kwargs)


_GROSS_CODES = ("gross_weight", "gross_wt", "gross")


def _dec_or_none(raw):
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None


def gross_kg_from_bill_line(line, pack_kg=Decimal("0")) -> Decimal:
    """Gross typed on the bill row. Reel kg fills in only when that gross is absent."""
    calc = getattr(line, "rate_calc", None) or {}
    found = None
    for code in _GROSS_CODES:
        found = _dec_or_none((calc.get("inputs") or {}).get(code))
        if found is not None:
            break
    if found is None:
        for row in calc.get("results") or []:
            if (row.get("code") or "") not in _GROSS_CODES:
                continue
            found = _dec_or_none(row.get("value"))
            if found is not None:
                break
    if found is None:
        found = Decimal(line.units or 0) + Decimal(pack_kg or 0)
    return found.quantize(Decimal("0.001"))


def _packing_rows(rows, material_attr="packaging_type_id"):
    out = []
    for row in rows:
        qty = row.qty
        if not qty or qty <= 0:
            continue
        out.append((getattr(row, material_attr), qty, row.actual_weight_kg))
    return out


class Bill(models.Model):
    """Sales invoice. Entered directly (INTAC sales voucher) or converted from a dispatch slip.

    Two identities on purpose:
      * ``bill_uid`` — SB########, minted once, never editable. The database key
        every other record (receipts, ledger, adjustments) should refer to.
      * ``bill_no`` — printed number in financial-year series ``26-27/008636``.
        Auto-suggested but the office may overwrite it (INTAC continuity).
    """

    UID_PREFIX = "SB"
    UID_DIGITS = 8

    class DocType(models.TextChoices):
        INVOICE = "INV", "Sales invoice"
        SERVICE = "SVC", "Service charges invoice"
        CREDIT_NOTE = "CRN", "Credit note"
        CREDIT_NO_INV = "CRX", "Credit note (no stock)"
        DEBIT_NOTE = "DBN", "Sales debit note"

    class SupplyType(models.TextChoices):
        B2B = "B2B", "B2B — registered buyer"
        SEZWP = "SEZWP", "SEZ with payment of tax"
        SEZWOP = "SEZWOP", "SEZ without payment of tax"
        EXPWP = "EXPWP", "Export with payment of tax"
        EXPWOP = "EXPWOP", "Export without payment of tax"
        DEXP = "DEXP", "Deemed export"

    CREDIT_TYPES = (DocType.CREDIT_NOTE, DocType.CREDIT_NO_INV)
    AMOUNT_ONLY_TYPES = (DocType.CREDIT_NO_INV, DocType.DEBIT_NOTE)
    STOCK_OUT_TYPES = (DocType.INVOICE,)
    STOCK_IN_TYPES = (DocType.CREDIT_NOTE,)
    NOTE_TYPES = (DocType.CREDIT_NOTE, DocType.CREDIT_NO_INV, DocType.DEBIT_NOTE)
    EXPORT_SUPPLY = (SupplyType.EXPWP, SupplyType.EXPWOP, SupplyType.DEXP)
    SALES_ACCOUNTS = (
        "SALE A/C",
        "SERVICE A/C",
        "EXPORT SALES",
        "SALES RETURN",
    )

    class EinvStatus(models.TextChoices):
        NOT_REQUIRED = "not_required", "Not reported"
        PENDING = "pending", "Queued"
        GENERATED = "generated", "IRN generated"
        CANCELLED = "cancelled", "Cancelled at portal"
        FAILED = "failed", "Failed"

    bill_uid = models.CharField(
        max_length=16, unique=True, blank=True, editable=False,
        help_text="Immutable internal id — SB00000001. Never changes once saved.",
    )
    bill_no = models.CharField(
        max_length=24, unique=True, blank=True, verbose_name="Invoice No.",
        help_text="Printed number, FY series 26-27/000001. Editable.",
    )
    fy_label = models.CharField(max_length=7, blank=True, editable=False)
    party = models.ForeignKey(Party, on_delete=models.PROTECT, related_name="bills")
    # Inventory sales invoices still own a dispatch slip (challan or auto-stub).
    # Service / financial-only vouchers leave this empty — no stock movement.
    dispatch = models.OneToOneField(
        Dispatch, on_delete=models.PROTECT, related_name="bill",
        null=True, blank=True,
        help_text="Required for stock-out invoices. Empty for service / financial notes.",
    )
    bill_date = models.DateField(default=timezone.localdate)
    bill_format = models.ForeignKey(
        "BillFormat", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bills", verbose_name="Print format",
        help_text="Leave empty to print with the default format.",
    )

    # Invoice header details (see BILL PK33 layout)
    consignee_name = models.CharField(max_length=160, blank=True, verbose_name="Shipped to")
    consignee_address = models.TextField(blank=True)
    consignee_gstin = models.CharField(max_length=15, blank=True)
    gr_no = models.CharField(max_length=40, blank=True, verbose_name="G/R No.")
    gr_date = models.DateField(null=True, blank=True, verbose_name="G/R Date")
    order_no = models.CharField(max_length=40, blank=True)
    order_date = models.DateField(null=True, blank=True)
    challan_no = models.CharField(max_length=40, blank=True)
    challan_date = models.DateField(null=True, blank=True)
    transporter = models.CharField(max_length=120, blank=True, verbose_name="Transport")
    salesman = models.CharField(max_length=80, blank=True, verbose_name="Sales Man")
    commission = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    due_date = models.DateField(null=True, blank=True)
    banker = models.CharField(max_length=120, blank=True)
    packet = models.CharField(max_length=40, blank=True)
    weight = models.CharField(max_length=40, blank=True)
    bags = models.CharField(max_length=40, blank=True, verbose_name="No. of Bag.")
    cd_percent = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"), verbose_name="CD %",
    )
    detail_notes = models.TextField(blank=True, verbose_name="Description")
    notes = models.CharField(max_length=200, blank=True)
    sales_account = models.CharField(
        max_length=80, blank=True, default="SALE A/C", verbose_name="Sales A/c",
    )
    is_cash = models.BooleanField(default=False, verbose_name="Cash Sales")
    reel_return = models.CharField(
        max_length=8, blank=True, default="",
        help_text="Credit note only. empty = empty reel plus residual copper. full = packed reel on the product.",
    )
    declared_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"),
        verbose_name="Amount",
        help_text="Header amount for financial-only credit / debit notes.",
    )
    apply_round_off = models.BooleanField(default=True, verbose_name="Round Off")

    # Totals
    sub_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    other_charges_bt = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"), verbose_name="O.Chg.B.T",
    )
    taxable = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    cgst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    sgst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    igst = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    other_charges_at = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0"), verbose_name="O.Chg.A.T",
    )
    round_off = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0"))
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    # ---- GST document character (drives the e-invoice payload)
    doc_type = models.CharField(
        max_length=3, choices=DocType.choices, default=DocType.INVOICE, verbose_name="Document",
    )
    SALE_COPPER = "copper"
    SALE_FINISHED = "finished"
    SALE_TYPES = ((SALE_COPPER, "Copper Sale"), (SALE_FINISHED, "Finished Sale"))
    sale_type = models.CharField(
        max_length=8, choices=SALE_TYPES, default=SALE_COPPER, db_index=True,
        help_text="Copper Sale: packing / weight / rate sheet. Finished Sale: simple qty x rate bill.",
    )
    supply_type = models.CharField(
        max_length=6, choices=SupplyType.choices, default=SupplyType.B2B, verbose_name="Supply type",
    )
    reverse_charge = models.BooleanField(default=False, verbose_name="Reverse charge")
    against_bill = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_debit_notes",
        verbose_name="Against invoice",
        help_text="Original invoice a credit / debit note is raised against.",
    )
    against_bill_no = models.CharField(
        max_length=24, blank=True, verbose_name="Against invoice no.",
        help_text="Use when the original invoice predates this system.",
    )
    against_bill_date = models.DateField(null=True, blank=True)

    # ---- Export / SEZ
    port_code = models.CharField(max_length=10, blank=True)
    country_code = models.CharField(max_length=2, blank=True, verbose_name="Buyer country")
    foreign_currency = models.CharField(max_length=3, blank=True, verbose_name="Currency")

    # ---- E-way bill inputs (Part-A can ride along with the IRN request)
    transporter_gstin = models.CharField(max_length=15, blank=True)
    transport_mode = models.CharField(
        max_length=1, blank=True,
        choices=[("1", "Road"), ("2", "Rail"), ("3", "Air"), ("4", "Ship")],
    )
    vehicle_number = models.CharField(max_length=20, blank=True)
    distance_km = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="Distance (km)",
        help_text="0 lets the portal work it out from the PIN codes.",
    )

    # ---- What the portal gave back. Stored verbatim: these are legal artefacts.
    einv_status = models.CharField(
        max_length=13, choices=EinvStatus.choices, default=EinvStatus.NOT_REQUIRED,
        verbose_name="E-invoice",
    )
    irn = models.CharField(max_length=64, blank=True, db_index=True, verbose_name="IRN")
    ack_no = models.CharField(max_length=32, blank=True)
    ack_date = models.CharField(max_length=32, blank=True)
    signed_invoice = models.TextField(blank=True)
    signed_qr = models.TextField(blank=True)
    einv_error = models.TextField(blank=True)
    einv_reported_at = models.DateTimeField(null=True, blank=True)
    einv_cancelled_at = models.DateTimeField(null=True, blank=True)
    ewb_no = models.CharField(max_length=20, blank=True, verbose_name="E-way bill no.")
    ewb_valid_till = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering = ["-bill_date", "-id"]
        indexes = [
            # Party ledger / "latest bills for this customer" — avoids sorting
            # the whole bills table once it grows into lakhs of rows.
            models.Index(fields=["party", "-bill_date", "-id"], name="bill_party_date_recent"),
            # Default list ordering (register pages) on a large table.
            models.Index(fields=["-bill_date", "-id"], name="bill_date_recent"),
        ]

    def __str__(self):
        return f"{self.voucher_title} {self.bill_no} → {self.party.name}"

    @property
    def is_credit(self) -> bool:
        return self.doc_type in self.CREDIT_TYPES

    @property
    def is_amount_only(self) -> bool:
        return self.doc_type in self.AMOUNT_ONLY_TYPES

    @property
    def is_note(self) -> bool:
        return self.doc_type in self.NOTE_TYPES

    @property
    def ignores_booking_ledger(self) -> bool:
        """Credit notes and sales debit notes never touch the booking ledger."""
        return self.doc_type in self.NOTE_TYPES

    @property
    def needs_dispatch(self) -> bool:
        return self.doc_type in self.STOCK_OUT_TYPES

    @property
    def is_bill_first(self) -> bool:
        """True when this invoice was typed directly, not fetched from a slip.

        Bill-first invoices own their packing entry; the slip they create is
        rebuilt from the bill on every save. Slip-first invoices only carry the
        slip's packing snapshot and ignore any packing posted on the bill.
        """
        if not self.needs_dispatch:
            return False
        if not self.dispatch_id:
            return True
        return (self.dispatch.notes or "").startswith(Dispatch.STUB_NOTE_PREFIX)

    @property
    def affects_stock_in(self) -> bool:
        return self.doc_type in self.STOCK_IN_TYPES

    @property
    def is_export(self) -> bool:
        return self.doc_type == self.DocType.INVOICE and self.supply_type in self.EXPORT_SUPPLY

    @property
    def voucher_kind(self) -> str:
        if self.is_export:
            return "export"
        return {
            self.DocType.INVOICE: "invoice",
            self.DocType.SERVICE: "service",
            self.DocType.CREDIT_NOTE: "credit",
            self.DocType.CREDIT_NO_INV: "credit_no_inv",
            self.DocType.DEBIT_NOTE: "debit",
        }.get(self.doc_type, "invoice")

    @property
    def voucher_title(self) -> str:
        if self.is_export:
            return "Export Invoice"
        return {
            self.DocType.INVOICE: "Sales Invoice",
            self.DocType.SERVICE: "Service Charges Invoice",
            self.DocType.CREDIT_NOTE: "Credit Note",
            self.DocType.CREDIT_NO_INV: "Credit Note Without Inventory",
            self.DocType.DEBIT_NOTE: "Sales Debit Note",
        }.get(self.doc_type, "Sales Invoice")

    @property
    def ledger_particular(self) -> str:
        return f"{self.voucher_title} {self.bill_no}"

    @property
    def einv_typ(self) -> str:
        if self.doc_type in self.CREDIT_TYPES:
            return self.DocType.CREDIT_NOTE
        if self.doc_type == self.DocType.DEBIT_NOTE:
            return self.DocType.DEBIT_NOTE
        return self.DocType.INVOICE

    @property
    def number_label(self) -> str:
        if self.doc_type in self.CREDIT_TYPES:
            return "Cr. Note #"
        if self.doc_type == self.DocType.DEBIT_NOTE:
            return "Invoice #"
        return "Invoice No."

    @classmethod
    def kind_to_doc_type(cls, kind: str) -> str:
        return {
            "invoice": cls.DocType.INVOICE,
            "export": cls.DocType.INVOICE,
            "service": cls.DocType.SERVICE,
            "credit": cls.DocType.CREDIT_NOTE,
            "credit_no_inv": cls.DocType.CREDIT_NO_INV,
            "debit": cls.DocType.DEBIT_NOTE,
        }.get(kind or "invoice", cls.DocType.INVOICE)

    @classmethod
    def default_sales_account(cls, kind: str) -> str:
        return {
            "invoice": "SALE A/C",
            "export": "EXPORT SALES",
            "service": "SERVICE A/C",
            "credit": "SALES RETURN",
            "credit_no_inv": "SALES RETURN",
            "debit": "SALE A/C",
        }.get(kind or "invoice", "SALE A/C")

    @classmethod
    def signed_expr(cls, field="grand_total"):
        from django.db.models import Case, DecimalField, F, When

        return Case(
            When(doc_type__in=cls.CREDIT_TYPES, then=-F(field)),
            default=F(field),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )

    @classmethod
    def signed_total_expr(cls):
        return cls.signed_expr("grand_total")

    # ---------------------------------------------------------- e-invoice

    @property
    def has_irn(self) -> bool:
        return bool(self.irn) and self.einv_status == self.EinvStatus.GENERATED

    @property
    def cancel_deadline(self):
        """The portal only accepts a cancellation within 24 hours of reporting."""
        if not self.einv_reported_at:
            return None
        return self.einv_reported_at + timedelta(hours=24)

    @property
    def can_cancel_at_portal(self) -> bool:
        deadline = self.cancel_deadline
        return bool(self.has_irn and deadline and timezone.now() < deadline)

    # ---------------------------------------------------------- numbering

    @classmethod
    def next_uid(cls) -> str:
        prefix, digits = cls.UID_PREFIX, cls.UID_DIGITS
        max_seq = 0
        for uid in cls.objects.filter(bill_uid__startswith=prefix).values_list("bill_uid", flat=True):
            tail = (uid or "")[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        while True:
            candidate = f"{prefix}{seq:0{digits}d}"
            if not cls.objects.filter(bill_uid=candidate).exists():
                return candidate
            seq += 1

    @classmethod
    def fy_label_for(cls, day=None) -> str:
        company = CompanyProfile.get()
        return financial_year_label(day, company.fy_start_month or 4)

    @classmethod
    def next_bill_no(cls, day=None, *, kind=None, doc_type=None) -> str:
        """Invoice ``26-27/000001``. Credit note ``CR-26-27/000001`` — own serial.

        Invoice serial restarts every FY at ``bill_number_start``. Credit notes
        use prefix ``CR-{fy}/`` and start at 1 so they never consume the invoice
        run. Existing numbers are scanned instead of counted.

        IRP document numbers are at most 16 characters, letters/digits/``/``/``-``
        only — underscore is not portal-safe, so the prefix is ``CR-`` not ``CR_``.
        """
        company = CompanyProfile.get()
        fy = cls.fy_label_for(day)
        credit = (
            doc_type in cls.CREDIT_TYPES if doc_type
            else kind in ("credit", "credit_no_inv")
        )
        if credit:
            prefix = f"CR-{fy}/"
            digits = min(company.bill_number_digits or 6, max(1, 16 - len(prefix)))
            max_seq = 0
        else:
            prefix = f"{fy}/"
            digits = company.bill_number_digits or 6
            max_seq = (company.bill_number_start or 1) - 1
        for no in cls.objects.filter(bill_no__startswith=prefix).values_list("bill_no", flat=True):
            tail = (no or "")[len(prefix):].strip()
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
        seq = max_seq + 1
        while True:
            candidate = f"{prefix}{seq:0{digits}d}"
            if not cls.objects.filter(bill_no=candidate).exists():
                return candidate
            seq += 1

    def save(self, *args, **kwargs):
        if self.pk:
            # bill_uid is write-once: ignore anything set on the instance.
            existing = type(self).objects.filter(pk=self.pk).values_list("bill_uid", flat=True).first()
            if existing:
                self.bill_uid = existing
        if not self.bill_uid:
            self.bill_uid = self.next_uid()
        if not self.bill_no:
            self.bill_no = self.next_bill_no(self.bill_date, doc_type=self.doc_type)
        self.bill_no = self.bill_no.strip()
        self.fy_label = self.fy_label_for(self.bill_date)
        if not self.sales_account:
            self.sales_account = self.default_sales_account(self.voucher_kind)
        if self.against_bill_id and not self.against_bill_no:
            orig = self.against_bill
            self.against_bill_no = orig.bill_no
            if not self.against_bill_date:
                self.against_bill_date = orig.bill_date
        if self.dispatch_id and self.needs_dispatch:
            # Challan details follow the slip the bill was made from.
            if not self.challan_no:
                self.challan_no = self.dispatch.slip_no
            if not self.challan_date:
                self.challan_date = timezone.localdate(self.dispatch.created_at)
        # Stock-out invoices still get a stub slip (blank-bill / tests).
        # Service and financial-only vouchers must not create dispatch rows.
        if not self.dispatch_id and self.needs_dispatch:
            if not self.party_id:
                raise ValidationError("Party is required before saving a bill.")
            stub = Dispatch(
                party_id=self.party_id,
                transport_name=self.transporter or "",
                vehicle_number=normalize_vehicle_number(self.vehicle_number or ""),
                status=Dispatch.Status.DRAFT,
                notes=Dispatch.STUB_NOTE_PREFIX,
                created_by_id=self.created_by_id,
            )
            stub.save()
            stub.align_to_date(self.bill_date)
            self.dispatch = stub
            if not self.challan_no:
                self.challan_no = stub.slip_no
            if not self.challan_date:
                self.challan_date = self.bill_date
        super().save(*args, **kwargs)

    # ---------------------------------------------------------- totals

    @property
    def is_interstate(self) -> bool:
        company = CompanyProfile.get()
        party_state = self.party.state_code or company.state_code
        return party_state != company.state_code

    @staticmethod
    def _spread(total: Decimal, weights: list, base: list) -> list:
        """Nudge ``base`` so it adds up to ``total`` exactly, pro rata to ``weights``.

        Used when a typed Tax figure or a tax charge row disagrees with the sum of
        the per-line GST: the lines still have to reconcile with the header,
        because the e-invoice portal checks that and so does GSTR-1.
        """
        cent = Decimal("0.01")
        if not base:
            return []
        if sum(base) == total:
            return base
        weight_total = sum(weights)
        if weight_total <= 0:
            return [total] + [Decimal("0")] * (len(base) - 1)

        exact = [total * w / weight_total for w in weights]
        out = [e.quantize(cent, rounding=ROUND_DOWN) for e in exact]
        shortfall = int(((total - sum(out)) / cent).to_integral_value())
        order = sorted(range(len(out)), key=lambda i: exact[i] - out[i], reverse=True)
        step = cent if shortfall >= 0 else -cent
        for n in range(abs(shortfall)):
            out[order[n % len(out)]] += step
        return out

    def recompute_totals(self, tax_override=None):
        """Line amounts → other charges → taxable → GST split → invoice value.

        Mirrors the purchase voucher: charge rows sit before or after tax, rows
        flagged ``is_tax`` feed GST instead of the charge buckets. The GST split
        is written back onto every line so line sums always equal the header.
        """
        lines = list(self.lines.all())
        sub = Decimal("0")
        line_tax = Decimal("0")
        own_tax = []
        for line in lines:
            sub += line.amount
            own = (line.amount * (line.gst_percent or Decimal("0")) / Decimal("100")).quantize(Decimal("0.01"))
            own_tax.append(own)
            line_tax += own
        if not lines and self.is_amount_only:
            sub = self.declared_amount or Decimal("0")
        sub = sub.quantize(Decimal("0.01"))

        o_bt = Decimal("0")
        o_at = Decimal("0")
        charges = list(self.charges.select_related("charge_account"))
        for ch in charges:
            if ch.is_tax_line:
                continue
            if ch.before_after == PurchaseChargeAccount.BeforeAfter.BEFORE:
                o_bt += ch.signed_amount
            else:
                o_at += ch.signed_amount

        taxable = (sub + o_bt).quantize(Decimal("0.01"))

        tax_from_charges = Decimal("0")
        for ch in charges:
            if not ch.is_tax_line:
                continue
            amt = ch.amount or Decimal("0")
            if amt == 0 and (ch.percent or 0) > 0:
                amt = (taxable * ch.percent / Decimal("100")).quantize(Decimal("0.01"))
                type(ch).objects.filter(pk=ch.pk).update(amount=amt)
                ch.amount = amt
            tax_from_charges += amt if ch.add_less == PurchaseChargeAccount.AddLess.ADD else -amt

        if tax_override is not None:
            tax = Decimal(tax_override).quantize(Decimal("0.01"))
        else:
            tax = (line_tax + tax_from_charges).quantize(Decimal("0.01"))

        interstate = self.is_interstate
        per_line = self._spread(tax, [ln.amount for ln in lines], own_tax)
        cgst = sgst = igst = Decimal("0")
        for line, line_tax_amt in zip(lines, per_line):
            line.taxable_amount = line.amount
            if interstate:
                line.igst_amount = line_tax_amt
                line.cgst_amount = line.sgst_amount = Decimal("0")
            else:
                half = (line_tax_amt / 2).quantize(Decimal("0.01"))
                line.cgst_amount, line.sgst_amount = half, line_tax_amt - half
                line.igst_amount = Decimal("0")
            cgst += line.cgst_amount
            sgst += line.sgst_amount
            igst += line.igst_amount
        if lines:
            BillLine.objects.bulk_update(
                lines, ["taxable_amount", "cgst_amount", "sgst_amount", "igst_amount"],
            )
        elif interstate:
            igst = tax
        else:
            cgst = (tax / 2).quantize(Decimal("0.01"))
            sgst = tax - cgst
        self.cgst, self.sgst, self.igst = cgst, sgst, igst

        total = (taxable + tax + o_at).quantize(Decimal("0.01"))
        if self.apply_round_off:
            rounded = total.quantize(Decimal("1"))
            self.round_off = (rounded - total).quantize(Decimal("0.01"))
            self.grand_total = rounded
        else:
            self.round_off = Decimal("0")
            self.grand_total = total
        self.sub_total = sub
        self.other_charges_bt = o_bt.quantize(Decimal("0.01"))
        self.taxable = taxable
        self.other_charges_at = o_at.quantize(Decimal("0.01"))
        self.tax_amount = tax
        self.save(update_fields=[
            "sub_total", "other_charges_bt", "taxable", "other_charges_at",
            "cgst", "sgst", "igst", "round_off", "tax_amount", "grand_total",
        ])

    @property
    def amount_in_words(self) -> str:
        return rupees_in_words(self.grand_total)

    @property
    def total_qty(self) -> Decimal:
        return sum((line.units for line in self.lines.all()), Decimal("0"))

    @property
    def print_format(self) -> "BillFormat":
        return self.bill_format or BillFormat.get_default()

    @classmethod
    @transaction.atomic
    def from_dispatch(cls, dispatch: Dispatch, user=None) -> "Bill":
        """Create (or return) a sales bill using the slip's item lines.

        Qty comes from the slip. Rate and the rate-engine breakdown come from
        the product master (and this customer's last billed line/product
        inputs) so the office can edit them on the voucher. A non-zero rate
        typed on the dispatch line still wins for products without an engine.
        """
        if hasattr(dispatch, "bill") and dispatch.bill is not None:
            return dispatch.bill
        if dispatch.status == Dispatch.Status.CANCELLED:
            raise ValidationError("Cannot bill a cancelled dispatch slip.")
        bill = cls(
            party=dispatch.party,
            dispatch=dispatch,
            created_by=user,
            transporter=dispatch.transport_name or "",
            vehicle_number=dispatch.vehicle_number or "",
        )
        bill.save()
        dlines = list(
            dispatch.lines.select_related(
                "product", "product__unit", "product__category",
            ).prefetch_related("product__bom_lines", "packing_lines__packing_material")
        )
        last_by_product = {}
        booked_rod = {}
        pids = [ln.product_id for ln in dlines]
        if pids:
            last_by_product = {
                r["product_id"]: r
                for r in BillLine.objects.filter(
                    bill__party_id=dispatch.party_id, product_id__in=pids,
                )
                .order_by("product_id", "-bill__bill_date", "-bill__id", "-id")
                .distinct("product_id")
                .values("product_id", "rate", "rate_calc")
            }
            raw_ids = {
                bom.raw_material_id
                for line in dlines
                for bom in line.product.bom_lines.all()
            }
            if raw_ids:
                balances = Booking.customer_material_balances(
                    dispatch.party_id, raw_ids,
                )
                for line in dlines:
                    for bom in line.product.bom_lines.all():
                        row = balances.get(bom.raw_material_id) or {}
                        if (row.get("remaining") or 0) > 0 and (row.get("fifo_rate") or 0) > 0:
                            booked_rod[line.product_id] = row["fifo_rate"]
                            break
        for line in dlines:
            product = line.product
            last = last_by_product.get(product.pk) or {}
            last_calc = last.get("rate_calc") or {}
            seed_inputs = {
                row["code"]: row["value"]
                for row in last_calc.get("results") or []
                if row.get("kind") == "input"
                and row.get("scope") in ("line", "product")
                and row.get("value") is not None
            }
            from .returnable import (
                copy_dispatch_packing_to_bill_line, merge_packing_into_inputs,
                packing_qty_from_dispatch_line,
            )

            pack_qty = packing_qty_from_dispatch_line(line)
            if product.category_id:
                seed_inputs = merge_packing_into_inputs(
                    product.category, seed_inputs, pack_qty,
                )
            fifo_rod = booked_rod.get(product.pk)
            if fifo_rod:
                seed_inputs["rod_rate"] = float(fifo_rod)
            rate_calc = None
            if product.category_id:
                rate_calc = {
                    "category": product.category_id,
                    "inputs": seed_inputs,
                }
                if "show" in last_calc and last_calc["show"] is not None:
                    rate_calc["show"] = dict(last_calc["show"])
            if line.rate:
                rate = line.rate
            elif last.get("rate") is not None:
                rate = last["rate"]
            else:
                rate = product.sale_rate or Decimal("0")
            bline = BillLine.objects.create(
                bill=bill,
                product=product,
                description=product.name,
                units=line.units,
                unit_label=product.unit.code if product.unit_id else "NOS",
                rate=rate,
                gst_percent=product.gst_percent,
                hsn_code=product.hsn_code or "",
                rate_calc=rate_calc,
            )
            copy_dispatch_packing_to_bill_line(line, bline)
        bill.recompute_totals()
        dispatch.mark_billed()  # billed ⇒ always published
        return bill

    @transaction.atomic
    def ensure_dispatch_slip(self, user=None) -> "Dispatch":
        """Rewrite the owned slip from this bill, then align stock.

        Quantity stays the billed net. Gross is the gross stored on that bill row.
        The first call gates the slip; later calls post the stock difference.
        """
        if not self.pk:
            raise ValidationError("Save the bill before ensuring a dispatch slip.")
        product_lines = list(
            self.lines.filter(product__isnull=False).select_related(
                "product", "product__unit", "product__category",
            ).prefetch_related("packing_items").order_by("sort_order", "id")
        )
        if not product_lines:
            raise ValidationError("Add bill lines before creating a dispatch slip.")

        if self.dispatch_id:
            dispatch = self.dispatch
        else:
            dispatch = Dispatch(
                party=self.party,
                transport_name=self.transporter or "",
                vehicle_number=normalize_vehicle_number(self.vehicle_number or ""),
                status=Dispatch.Status.PUBLISHED,
                notes=f"Auto from bill {self.bill_no}",
                created_by=user or self.created_by,
            )
            dispatch.save()
            type(self).objects.filter(pk=self.pk).update(dispatch=dispatch)
            self.dispatch = dispatch

        # Refresh slip header + lines from the bill. The slip is this bill's face.
        dispatch.party = self.party
        dispatch.transport_name = self.transporter or ""
        dispatch.vehicle_number = (
            normalize_vehicle_number(self.vehicle_number) if self.vehicle_number else ""
        )
        if not dispatch.notes:
            dispatch.notes = f"Auto from bill {self.bill_no}"
        dispatch.status = Dispatch.Status.PUBLISHED
        dispatch.save()
        from .stock import StockQty

        from .returnable import copy_dispatch_packing_to_bill_line

        # Packing entered on the bill wins, row for row. Fall back to the slip
        # only when the line counts still match, so two lines of one product
        # cannot swap reels.
        saved_packing = [_packing_rows(line.packing_items.all()) for line in product_lines]
        if not any(saved_packing):
            old_lines = list(
                dispatch.lines.prefetch_related("packing_lines").order_by("id")
            )
            if len(old_lines) == len(product_lines):
                saved_packing = [
                    _packing_rows(d.packing_lines.all(), material_attr="packing_material_id")
                    for d in old_lines
                ]
            else:
                saved_packing = [[] for _ in product_lines]
        dispatch.lines.all().delete()
        for line, pack_rows in zip(product_lines, saved_packing):
            if StockQty.is_kg(line.product):
                pack_kg = sum((wt or Decimal("0") for _mid, _qty, wt in pack_rows), Decimal("0"))
                weight_kg = gross_kg_from_bill_line(line, pack_kg)
            elif StockQty.is_weight(line.product):
                weight_kg = line.units
            else:
                weight_kg = None
            dline = DispatchLine.objects.create(
                dispatch=dispatch,
                product=line.product,
                units=line.units,
                weight_kg=weight_kg,
                rate=line.rate,
            )
            for mid, qty, wt in pack_rows:
                DispatchPackingLine.objects.create(
                    dispatch_line=dline, packing_material_id=mid,
                    qty=qty, actual_weight_kg=wt or Decimal("0"),
                )
            copy_dispatch_packing_to_bill_line(dline, line)
        was_ungated = dispatch.gated_at is None
        if was_ungated:
            dispatch.gate_scan(
                user=user or self.created_by,
                confirm_method=Dispatch.GateConfirm.BILL,
            )
            dispatch.align_to_date(self.bill_date)
        else:
            dispatch.sync_issued_stock(user=user or self.created_by, day=self.bill_date)
            dispatch.ensure_implied_bom(user=user or self.created_by)
            self.sync_returnable_packing(user=user)
        header = {}
        if not self.challan_no:
            self.challan_no = dispatch.slip_no
            header["challan_no"] = self.challan_no
        if not self.challan_date:
            self.challan_date = self.bill_date
            header["challan_date"] = self.challan_date
        if header:
            type(self).objects.filter(pk=self.pk).update(**header)
        return dispatch

    @classmethod
    def equate_owned_slips(cls, user=None) -> int:
        """Rewrite every owned non-cancelled slip from its bill. Stock follows billed net."""
        n = 0
        bills = (
            cls.objects.exclude(dispatch_id=None)
            .exclude(dispatch__status=Dispatch.Status.CANCELLED)
            .select_related("dispatch")
            .defer("reel_return", "sale_type")
        )
        for bill in bills:
            if not bill.needs_dispatch:
                continue
            if not bill.lines.filter(product__isnull=False).exists():
                continue
            bill.ensure_dispatch_slip(user=user or bill.created_by)
            n += 1
        return n

    @transaction.atomic
    def sync_returnable_packing(self, user=None) -> bool:
        """Copy dispatch packing onto the bill (snapshot), then align the packing ledger."""
        if not self.dispatch_id or not self.needs_dispatch:
            return False
        dispatch = self.dispatch
        from .returnable import copy_dispatch_packing_to_bill_line, sync_dispatch_issue

        dlines = list(dispatch.lines.select_related("product").prefetch_related(
            "packing_lines__packing_material",
        ).order_by("id"))
        blines = list(
            self.lines.filter(product__isnull=False)
            .select_related("product")
            .order_by("sort_order", "id")
        )
        if len(dlines) == len(blines):
            pairs = list(zip(dlines, blines))
        else:
            unused = set(range(len(dlines)))
            pairs = []
            for bline in blines:
                idx = next(
                    (i for i in unused if dlines[i].product_id == bline.product_id),
                    None,
                )
                if idx is None:
                    continue
                unused.discard(idx)
                pairs.append((dlines[idx], bline))
        for dline, bline in pairs:
            if dline.product_id != bline.product_id:
                continue
            copy_dispatch_packing_to_bill_line(dline, bline)
        if dispatch.gated_at:
            return sync_dispatch_issue(dispatch, user=user or self.created_by)
        return False

    def _return_stock_net(self) -> dict:
        """product_id → qty already posted for this bill (returns + reverses)."""
        from collections import defaultdict
        from .stock import StockQty

        net = defaultdict(lambda: Decimal("0"))
        products = {}
        for row in StockLedger.objects.filter(bill=self).select_related("product", "product__unit"):
            net[row.product_id] += StockQty.from_deltas(row.product, row.delta_units, row.delta_kg)
            products[row.product_id] = row.product
        return net, products

    def _post_return_delta(self, product, qty, user=None):
        from .stock import StockQty

        if not qty:
            return
        du, dk = StockQty.to_deltas(product, abs(qty))
        if qty < 0:
            du, dk = -du, -dk
            reason = StockLedger.Reason.ADJUSTMENT
            note = f"Reverse credit {self.bill_no}"
        else:
            reason = StockLedger.Reason.SALES_RETURN
            note = f"Credit note {self.bill_no}"
        row = StockLedger.objects.create(
            product=product,
            delta_units=du,
            delta_kg=dk,
            reason=reason,
            entry_mode=EntryMode.MANUAL,
            bill=self,
            created_by=user or self.created_by,
            note=note,
        )
        stamp_created_at([row.pk], self.bill_date)

    @transaction.atomic
    def reverse_return_stock(self, user=None):
        """Bring this credit note's stock effect back to zero (append-only)."""
        net, products = self._return_stock_net()
        for pid, qty in net.items():
            if qty:
                self._post_return_delta(products[pid], -qty, user=user)

    @transaction.atomic
    def sync_return_stock(self, user=None):
        """Post a credit note into the ledger its toggle names. Idempotent on modify.

        ``empty`` — empty-reel ledger only. The product you picked stays, and
        stock does not move.
        ``full`` and blank — stock comes back, and so do the reels: the ones
        typed on the row, else the original bill's pro-rated by returned qty.
        """
        if not self.affects_stock_in:
            return
        from .returnable import copy_return_packing_from_original, sync_return_packing

        mode = self.reel_return or ""
        if mode == "empty":
            self.reverse_return_stock(user=user)
            sync_return_packing(self, user=user)
            return
        from collections import defaultdict

        desired = defaultdict(lambda: Decimal("0"))
        products = {}
        for line in self.lines.filter(product__isnull=False).select_related("product", "product__unit"):
            desired[line.product_id] += line.units or Decimal("0")
            products[line.product_id] = line.product
        current, posted = self._return_stock_net()
        products.update(posted)
        pids = set(desired) | set(current)
        for pid in pids:
            delta = desired.get(pid, Decimal("0")) - current.get(pid, Decimal("0"))
            if delta and pid in products:
                self._post_return_delta(products[pid], delta, user=user)
        copy_return_packing_from_original(self)
        sync_return_packing(self, user=user)

    @transaction.atomic
    def sync_customer_material_usage(self):
        """Replace pooled customer RM usage from current invoice lines and BOMs."""
        CustomerMaterialUsage.objects.filter(bill_line__bill=self).delete()
        if self.doc_type != self.DocType.INVOICE:
            return
        rows = []
        for line in self.lines.filter(product__isnull=False).prefetch_related(
            "product__bom_lines",
        ):
            boms = list(line.product.bom_lines.all())
            if boms:
                for bom in boms:
                    qty = (
                        (line.units or Decimal("0")) * bom.qty_per_unit
                    ).quantize(Decimal("0.0001"))
                    if qty > 0:
                        rows.append(CustomerMaterialUsage(
                            bill_line=line, product_id=bom.raw_material_id, qty=qty,
                        ))
                continue
            qty = (line.units or Decimal("0")).quantize(Decimal("0.0001"))
            if qty <= 0:
                continue
            # No recipe: bare wire consumes booked copper rod, and a booked
            # material sold as itself consumes its own lots. A finished wire or
            # compound line is drawn through its own booking_line.
            bare = line.product.stage == Product.Stage.BARE
            lots = Booking.remaining_material_lots(
                self.party_id, exclude_bill_id=self.pk,
            )
            if not bare:
                lots = [lot for lot in lots if lot["product_id"] == line.product_id]
                if not lots:
                    continue
            left = qty
            for lot in lots:
                if left <= 0:
                    break
                take = lot["remaining"] if lot["remaining"] < left else left
                if take <= 0:
                    continue
                lot["remaining"] -= take
                left -= take
                rows.append(CustomerMaterialUsage(
                    bill_line=line, product_id=lot["product_id"], qty=take,
                ))
            if left > 0:
                # Bills for more than every open lot covers: the excess is a
                # spot/open-rate draw, not tied to any booking. Still record
                # it against the line's own product so usage always sums to
                # the full billed qty.
                rows.append(CustomerMaterialUsage(
                    bill_line=line, product_id=line.product_id, qty=left,
                ))
        CustomerMaterialUsage.objects.bulk_create(rows)

    def delete_blockers(self) -> list[str]:
        n = self.credit_debit_notes.count()
        if n:
            return [f"{n} credit/debit note(s) still point at this bill."]
        return []

    @transaction.atomic
    def delete(self, *args, **kwargs):
        booking_ids = []
        if not self.ignores_booking_ledger:
            booking_ids = list(
                self.lines.filter(booking_line_id__isnull=False)
                .values_list("booking_line__booking_id", flat=True)
            )
        if self.affects_stock_in:
            self.reverse_return_stock()
        from .returnable import reverse_bill_packing

        reverse_bill_packing(self, user=self.created_by)
        party_id = self.party_id
        full_return = self.reel_return == "full"
        if full_return:
            booking_ids.extend(
                self.lines.filter(booking_line_id__isnull=False)
                .values_list("booking_line__booking_id", flat=True)
            )
        super().delete(*args, **kwargs)
        if party_id and (not self.ignores_booking_ledger or full_return):
            booking_ids.extend(Booking.sale_status_ids_for_party(party_id))
        Booking.refresh_status_ids(booking_ids)


class BillLine(models.Model):
    """One invoice row. ``components`` holds the INTAC rate build-up shown under
    the row: ``[{"factor": 1.814, "rate": 410, "amount": 743.74}, …]`` — when
    present their sum is the rate."""

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL)
    # NB: composite index (product, -id) lives in Meta — last-rate and history lookups.
    description = models.CharField(max_length=200)
    units = models.DecimalField(max_digits=12, decimal_places=3, verbose_name="Qty")
    unit_label = models.CharField(max_length=16, blank=True)
    rate = models.DecimalField(max_digits=12, decimal_places=2)
    discount_percent = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("0"), verbose_name="Dis%",
    )
    hsn_code = models.CharField(max_length=10, blank=True)
    gst_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))
    components = models.JSONField(default=list, blank=True)
    # Rate-engine snapshot: {"category": id, "inputs": {code: value},
    # "results": [{code, name, value, unit, is_rate, is_qty}, …]}.
    # Inputs are posted by the voucher UI; results + rate are recomputed
    # server-side on save so the stored breakdown always matches the rate.
    rate_calc = models.JSONField(null=True, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    booking_line = models.ForeignKey(
        "BookingLine", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bill_draws",
    )

    # Written by Bill.recompute_totals(). Stored rather than derived because the
    # e-invoice portal validates every line and reconciles them against the
    # header, so the split has to be the same numbers we printed and filed.
    taxable_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    cgst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    sgst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    igst_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["sort_order", "id"]
        indexes = [
            # "What did we bill this product at, most recently?" — powers the
            # last-rate default on the voucher and any product sales history.
            models.Index(fields=["product", "-id"], name="billline_product_recent"),
        ]

    @property
    def net_rate(self) -> Decimal:
        disc = (self.discount_percent or Decimal("0")) / Decimal("100")
        return (self.rate * (Decimal("1") - disc)).quantize(Decimal("0.01"))

    @property
    def unit_cost(self) -> Decimal:
        if not self.product_id:
            return Decimal("0")
        from .costing import unit_cost as _unit_cost

        as_of = self.bill.bill_date if self.bill_id else None
        return _unit_cost(self.product, as_of)

    @property
    def profit_per_unit(self) -> Decimal:
        return (self.net_rate - self.unit_cost).quantize(Decimal("0.01"))

    @property
    def amount(self) -> Decimal:
        return (self.units * self.net_rate).quantize(Decimal("0.01"))

    @property
    def tax_amount(self) -> Decimal:
        return self.cgst_amount + self.sgst_amount + self.igst_amount

    @property
    def total_with_tax(self) -> Decimal:
        return (self.taxable_amount + self.tax_amount).quantize(Decimal("0.01"))

    @property
    def component_rows(self) -> list:
        rows = []
        for raw in self.components or []:
            try:
                factor = Decimal(str(raw.get("factor") or "0"))
                rate = Decimal(str(raw.get("rate") or "0"))
            except (InvalidOperation, ValueError, TypeError):
                factor = rate = None
            if factor is None or rate is None:
                continue
            amount = raw.get("amount")
            amount = Decimal(str(amount)) if amount not in (None, "") else (factor * rate)
            rows.append({
                "factor": factor,
                "rate": rate,
                "amount": amount.quantize(Decimal("0.01")),
            })
        return rows

    @property
    def rate_calc_rows(self) -> list:
        """Printable breakdown rows from the rate-engine snapshot (shown ones only).

        Zero values stay off even when Print is ticked, including later reprints.
        Snapshots without a ``show`` map print formula rows only, still skipping 0.
        """
        from .rate_engine import is_zero_print_value, prints_on_bill

        calc = self.rate_calc or {}
        show = calc.get("show") if "show" in calc else None
        rows = []
        for res in calc.get("results") or []:
            code = res.get("code")
            if show is not None:
                if not prints_on_bill(res, show):
                    continue
            else:
                if res.get("kind") == "input":
                    continue
                if is_zero_print_value(res.get("value")):
                    continue
            try:
                value = Decimal(str(res.get("value")))
            except (InvalidOperation, ValueError, TypeError):
                continue
            unit = res.get("unit") or ""
            is_qty = bool(res.get("is_qty"))
            is_rate = bool(res.get("is_rate"))
            rows.append({
                "code": code,
                "label": res.get("name") or code,
                "value": value.quantize(Decimal("0.01")),
                "unit": unit,
                "in_qty": is_qty or (
                    not is_rate and unit.strip().lower() in {"kg", "nos", "m", "mm", "g"}
                ),
            })
        return rows

    def _clear_booking_link_if_note(self):
        if not self.booking_line_id or not self.bill_id:
            return
        parent = self._state.fields_cache.get("bill")
        if parent is not None and parent.pk == self.bill_id:
            doc = parent.doc_type
        else:
            doc = Bill.objects.filter(pk=self.bill_id).values_list(
                "doc_type", flat=True,
            ).first()
        if doc in Bill.NOTE_TYPES:
            # A full return keeps the booking the original bill drew, so
            # remaining qty comes back. Every other note stays unlinked.
            if doc == Bill.DocType.CREDIT_NOTE:
                parent = self._state.fields_cache.get("bill")
                if parent is not None and parent.pk == self.bill_id:
                    reel = parent.reel_return or ""
                else:
                    reel = Bill.objects.filter(pk=self.bill_id).values_list(
                        "reel_return", flat=True,
                    ).first() or ""
                if reel == "full":
                    return
            self.booking_line = None

    def _credit_parent(self):
        if not self.bill_id:
            return None
        parent = self._state.fields_cache.get("bill")
        if parent is None or parent.pk != self.bill_id:
            parent = Bill.objects.filter(pk=self.bill_id).only(
                "doc_type", "reel_return", "against_bill_id",
            ).first()
        if parent is None or parent.doc_type != Bill.DocType.CREDIT_NOTE:
            return None
        return parent

    def _locked_credit_rate(self, posted_rate):
        """Rate a credit note must keep. The mill snapshot must not replace it.

        A full return that is tied to a booking uses that lot's booked rate.
        Otherwise the rate already on the original bill for this product.
        A positive rate typed on the voucher is kept when that bill has none.
        """
        parent = self._credit_parent()
        if parent is None:
            return None
        if (parent.reel_return or "") == "full" and self.booking_line_id:
            booked = self.booking_line.booked_rate
            if booked and booked > 0:
                return booked
        if parent.against_bill_id and self.product_id:
            original = (
                BillLine.objects.filter(
                    bill_id=parent.against_bill_id,
                    product_id=self.product_id,
                    rate__gt=0,
                )
                .order_by("sort_order", "id")
                .values_list("rate", flat=True)
                .first()
            )
            if original:
                return original
        if posted_rate and posted_rate > 0:
            return posted_rate
        return None

    def _stamp_credit_rate(self, rate):
        self.rate = rate
        calc = self.rate_calc
        if not isinstance(calc, dict) or calc.get("inputs") is None:
            return
        calc = dict(calc)
        inputs = dict(calc.get("inputs") or {})
        inputs["rod_rate"] = float(rate)
        inputs["drawing"] = 0
        inputs["bunching"] = 0
        calc["inputs"] = inputs
        results = []
        for row in calc.get("results") or []:
            if not isinstance(row, dict):
                results.append(row)
                continue
            row = dict(row)
            if row.get("is_rate") or row.get("code") == "rod_rate":
                row["value"] = float(rate)
            elif row.get("code") in ("drawing", "bunching"):
                row["value"] = 0
            results.append(row)
        if results:
            calc["results"] = results
        self.rate_calc = calc

    def save(self, *args, **kwargs):
        self._clear_booking_link_if_note()
        if self.product_id:
            if not self.hsn_code:
                self.hsn_code = self.product.hsn_code or ""
            if not self.unit_label and self.product.unit_id:
                self.unit_label = self.product.unit.code
        posted_rate = self.rate
        if (self.rate_calc or {}).get("inputs") is not None:
            from .rate_engine import snapshot_bill_line  # lazy: avoids import cycle

            snapshot_bill_line(self)
        else:
            rows = self.component_rows
            if rows:
                self.rate = sum((r["amount"] for r in rows), Decimal("0")).quantize(Decimal("0.01"))
                posted_rate = self.rate
        locked = self._locked_credit_rate(posted_rate)
        if locked is not None:
            self._stamp_credit_rate(locked)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = list(dict.fromkeys([*update_fields, "rate", "rate_calc"]))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.description} × {self.units}"


class CustomerMaterialUsage(models.Model):
    """BOM-derived draw from a customer's pooled raw-material booking balance."""

    bill_line = models.ForeignKey(
        BillLine, on_delete=models.CASCADE, related_name="customer_material_usages",
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="customer_material_usages",
    )
    qty = models.DecimalField(
        max_digits=14, decimal_places=4,
        validators=[MinValueValidator(Decimal("0.0001"))],
    )

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["bill_line", "product"],
                name="uniq_customer_material_usage_per_bill_line",
            ),
        ]


class BillPackingLine(models.Model):
    """Frozen packing snapshot copied from DispatchPackingLine. Not a ledger write."""

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="packing_lines")
    bill_line = models.ForeignKey(BillLine, on_delete=models.CASCADE, related_name="packing_items")
    packaging_type = models.ForeignKey(
        PackingMaterial, on_delete=models.PROTECT, related_name="bill_packing_rows",
    )
    qty = models.DecimalField(
        max_digits=12, decimal_places=3, validators=[MinValueValidator(Decimal("0.001"))],
    )
    actual_weight_kg = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["bill_line", "packaging_type"],
                name="uniq_packing_type_per_bill_line",
            ),
        ]

    def __str__(self):
        return f"{self.packaging_type.code} × {self.qty}"


class BillChargeLine(models.Model):
    """Other charge / tax row on a sales bill — e.g. ``Add BILTI CHARGES 200.00``.

    Shares the purchase Other Charges master so the office maintains one list.
    """

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="charges")
    charge_account = models.ForeignKey(
        PurchaseChargeAccount, on_delete=models.PROTECT, related_name="bill_lines",
    )
    percent = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0"))
    before_after = models.CharField(
        max_length=10,
        choices=PurchaseChargeAccount.BeforeAfter.choices,
        default=PurchaseChargeAccount.BeforeAfter.AFTER,
    )
    add_less = models.CharField(
        max_length=10,
        choices=PurchaseChargeAccount.AddLess.choices,
        default=PurchaseChargeAccount.AddLess.ADD,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    is_tax_line = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.charge_account.name} {self.amount}"

    @property
    def signed_amount(self) -> Decimal:
        amt = self.amount or Decimal("0")
        return amt if self.add_less == PurchaseChargeAccount.AddLess.ADD else -amt

    def save(self, *args, **kwargs):
        if self.charge_account_id:
            self.is_tax_line = self.charge_account.is_tax
        super().save(*args, **kwargs)


class EInvoiceLog(models.Model):
    """Every conversation with the portal, kept for disputes and audits.

    Credentials are scrubbed before anything is written here.
    """

    class Action(models.TextChoices):
        GENERATE = "generate", "Generate IRN"
        CANCEL = "cancel", "Cancel IRN"
        FETCH = "fetch", "Fetch by IRN"
        EWAYBILL = "ewaybill", "E-way bill"

    bill = models.ForeignKey(Bill, on_delete=models.CASCADE, related_name="einvoice_logs")
    action = models.CharField(max_length=10, choices=Action.choices)
    provider = models.CharField(max_length=40, blank=True)
    ok = models.BooleanField(default=False)
    request = models.JSONField(default=dict, blank=True)
    response = models.JSONField(default=dict, blank=True)
    message = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_action_display()} {self.bill.bill_no} {'ok' if self.ok else 'failed'}"


def default_format_elements() -> list:
    """Starter header/footer boxes, positioned in mm inside their band."""

    def text(el_id, band, x, y, w, h, body, **kw):
        el = {
            "id": el_id, "band": band, "type": "text", "x": x, "y": y, "w": w, "h": h,
            "text": body, "font": "Arial", "size": 9, "lh": 1.25, "bold": False,
            "italic": False, "underline": False, "align": "left", "color": "#000000",
        }
        el.update(kw)
        return el

    return [
        text("h1", "header", 0, 4, 70, 12, "{{company_name}}", size=20, bold=True, italic=True),
        text("h2", "header", 72, 1, 60, 18,
             "SHRI GANESHAY NAMAH\nSHRI SHYAM DEVAY NAMAH\nESTIMATE", size=8, align="center"),
        text("h3", "header", 72, 17, 60, 10, "R.C.C", font="Georgia", size=17, bold=True, align="center"),
        text("h4", "header", 136, 6, 58, 14, "{{company_address}}\nGSTIN {{company_gstin}}",
             size=8, align="right", color="#333333"),
        text("f1", "footer", 0, 1, 120, 22,
             "Terms And Conditions :\nGOODS ONCE SOLD WILL NOT BE TAKEN BACK.\n"
             "1. Our responsibility ceases as soon as the goods leave our godown.\n"
             "2. Payment strictly within 7 days otherwise int. @24% p.a. will be charged.\n"
             "3. Dispute if any subject to Delhi Jurisdiction.", size=7.5),
        text("f2", "footer", 130, 1, 64, 6, "For {{company_name}}", bold=True, align="right"),
        text("f3", "footer", 130, 16, 64, 6, "AUTHORISED SIGNATORY", size=8, italic=True, align="right"),
        text("f4", "footer", 0, 23, 60, 4, "Page {{page}} of {{pages}}", size=7, color="#555555"),
    ]


class BillFormat(models.Model):
    """A printable A4 bill layout, edited straight on the preview page.

    Header and footer are free bands: each holds text and photo boxes placed in
    millimetres, and their heights are dragged to taste. Whatever is left in the
    middle is the body area — party block, item table, totals — which flows onto
    extra pages automatically when the items do not fit.
    """

    TOKENS = [
        ("{{company_name}}", "Company name"),
        ("{{company_address}}", "Company address"),
        ("{{company_gstin}}", "Company GSTIN"),
        ("{{company_phone}}", "Company phone"),
        ("{{company_email}}", "Company email"),
        ("{{bank_details}}", "Bank details"),
        ("{{bill_no}}", "Invoice number"),
        ("{{bill_date}}", "Invoice date"),
        ("{{party_name}}", "Customer name"),
        ("{{page}}", "Page number"),
        ("{{pages}}", "Total pages"),
    ]

    FONTS = [
        "Arial", "Helvetica", "Times New Roman", "Georgia", "Courier New",
        "Verdana", "Tahoma", "Trebuchet MS", "Impact",
    ]

    name = models.CharField(max_length=80, unique=True)
    is_default = models.BooleanField(default=False)
    non_gst = models.BooleanField(
        default=False,
        verbose_name="Non-GST format",
        help_text="Hides the GSTIN lines, the dispatch meta block (weight, bags, G/R, "
                  "order, challan, transporter, salesman, banker, packet, CD%), the "
                  "GST% column and the GST total.",
    )
    header_height_mm = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("30"))
    footer_height_mm = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal("26"))
    page_margin_mm = models.DecimalField(max_digits=4, decimal_places=1, default=Decimal("8"))
    elements = models.JSONField(default=default_format_elements, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )

    class Meta:
        ordering = ["-is_default", "name"]
        verbose_name = "Bill PDF format"
        verbose_name_plural = "Bill PDF formats"

    def __str__(self):
        return self.name

    @classmethod
    def get_default(cls) -> "BillFormat":
        obj = cls.objects.filter(is_default=True).first() or cls.objects.first()
        return obj if obj else cls.objects.create(name="Standard A4", is_default=True)

    def save(self, *args, **kwargs):
        if not self.name:
            self.name = "Standard A4"
        super().save(*args, **kwargs)
        if self.is_default:
            type(self).objects.exclude(pk=self.pk).update(is_default=False)
        elif not type(self).objects.filter(is_default=True).exists():
            type(self).objects.filter(pk=self.pk).update(is_default=True)

    def duplicate(self, name: str) -> "BillFormat":
        return type(self).objects.create(
            name=name,
            is_default=False,
            non_gst=self.non_gst,
            header_height_mm=self.header_height_mm,
            footer_height_mm=self.footer_height_mm,
            page_margin_mm=self.page_margin_mm,
            elements=self.elements,
        )

    def token_context(self, bill=None) -> dict:
        company = CompanyProfile.get()
        ctx = {
            "company_name": company.name,
            "company_address": company.address,
            "company_gstin": company.gstin,
            "company_phone": company.phone,
            "company_email": company.email,
            "bank_details": company.bank_details,
            "bill_no": bill.bill_no if bill else "",
            "bill_date": f"{bill.bill_date:%d/%m/%Y}" if bill else "",
            "party_name": bill.party.name if bill else "",
            "voucher_title": bill.voucher_title if bill else "",
            "gr_no": bill.gr_no if bill else "",
            "order_no": bill.order_no if bill else "",
            "challan_no": bill.challan_no if bill else "",
            "transporter": bill.transporter if bill else "",
            "salesman": bill.salesman if bill else "",
            "banker": bill.banker if bill else "",
            "weight": bill.weight if bill else "",
            "packet": bill.packet if bill else "",
        }
        return {k: (v or "") for k, v in ctx.items()}

    def elements_for(self, bill=None) -> list:
        """Elements with data tokens filled in. ``{{page}}``/``{{pages}}`` are
        left for the page renderer, which knows the page count."""
        tokens = self.token_context(bill)
        out = []
        for raw in self.elements or []:
            el = dict(raw)
            if el.get("type") == "text":
                text = el.get("text") or ""
                for key, value in tokens.items():
                    text = text.replace("{{%s}}" % key, str(value))
                el["text"] = text
            out.append(el)
        return out


class BillFormatAsset(models.Model):
    """Logo / signature photo uploaded from the format designer."""

    file = models.FileField(upload_to="bill_format/")
    name = models.CharField(max_length=120, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.name or self.file.name


class ProductCategory(models.Model):
    """Rate-engine product family (Copper Cable, PVC Compound, Charak Job…).

    Owns named rate variables + formulas. The engine in ``core/rate_engine.py``
    evaluates the formulas as a dependency chain; ``is_rate`` feeds the
    bill-line rate and ``is_qty`` feeds the bill-line quantity.

    ``goods_type`` is a booking/stock label only. It does not change rate math.
    """

    class GoodsType(models.TextChoices):
        RAW_MATERIAL = "raw_material", "Raw Material"
        FINISHED_GOODS = "finished_goods", "Finished Goods"

    name = models.CharField(max_length=80, unique=True)
    code = models.SlugField(
        max_length=40, unique=True,
        help_text="Stable identifier, e.g. copper-cable. Auto-slugged from name.",
    )
    description = models.CharField(max_length=200, blank=True)
    goods_type = models.CharField(
        max_length=20,
        choices=GoodsType.choices,
        blank=True,
        default="",
        db_index=True,
        help_text="Raw Material or Finished Goods. Unused by the rate engine.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "product categories"

    def __str__(self):
        return self.name

    def as_api(self) -> dict:
        return {
            "id": self.pk,
            "name": self.name,
            "code": self.code,
            "goods_type": self.goods_type or "",
        }

    @staticmethod
    def proposed_goods_type(name: str) -> str:
        """Conservative name hint for existing rows. Empty = operator must pick."""
        key = (name or "").strip().upper()
        if "FINISHED" in key:
            return ProductCategory.GoodsType.FINISHED_GOODS
        if key in {"COPER", "COPPER"}:
            return ProductCategory.GoodsType.RAW_MATERIAL
        return ""

    def delete_blockers(self) -> list[str]:
        count = self.products.count()
        if count:
            return [f"{count} product(s) still use this category."]
        return []


class RateCardEntry(models.Model):
    """Global market rate shared across categories — copper rate, PVC rate…

    Variables with scope ``global`` read their value from here by ``code``,
    so one update moves every product that references it.
    """

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    value = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0"))
    unit = models.CharField(max_length=16, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "rate card entries"

    def __str__(self):
        return f"{self.name} = {self.value}"


class RateVariable(models.Model):
    """Named input of a category's rate sheet. Scope decides where the value lives."""

    class Scope(models.TextChoices):
        CONSTANT = "constant", "Constant (category)"
        GLOBAL = "global", "Rate card (global)"
        PRODUCT = "product", "Per product"
        LINE = "line", "Per voucher line"

    category = models.ForeignKey(
        ProductCategory, on_delete=models.CASCADE, related_name="variables",
    )
    code = models.SlugField(
        max_length=40,
        help_text="Identifier used in formulas: lowercase, digits, underscores. e.g. rod_rate",
    )
    name = models.CharField(max_length=80)
    scope = models.CharField(max_length=10, choices=Scope.choices, default=Scope.PRODUCT)
    unit = models.CharField(max_length=16, blank=True)
    default_value = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0"))
    show_on_bill = models.BooleanField(
        default=False, help_text="Unused. Kept so old snapshots still load.",
    )
    is_processing_cost = models.BooleanField(
        default=False,
        help_text="Include this input in Processing / Drawing Rate on detailed reports (summed).",
    )
    packaging_type = models.ForeignKey(
        "PackingMaterial",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="rate_variables",
        help_text="Optional. Seed this input from bill packing qty for tare. Ledger counts come from bill packing rows.",
    )
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["category", "code"], name="uniq_variable_code_per_category"),
            models.UniqueConstraint(
                fields=["category", "packaging_type"],
                condition=models.Q(packaging_type__isnull=False),
                name="uniq_packaging_type_per_category_variable",
            ),
        ]

    def __str__(self):
        return f"{self.category.code}.{self.code}"


class RateFormula(models.Model):
    """Computed row of a category's rate sheet, e.g. ``net_weight = gross - reels*0.15``."""

    category = models.ForeignKey(
        ProductCategory, on_delete=models.CASCADE, related_name="formulas",
    )
    code = models.SlugField(max_length=40)
    name = models.CharField(max_length=80)
    expression = models.TextField(
        help_text="Arithmetic over variable/formula codes. ^ = power, x% = x/100. "
                  "Functions: IF, ROUND, MIN, MAX, ABS, FLOOR, CEIL, SQRT.",
    )
    unit = models.CharField(max_length=16, blank=True)
    is_rate = models.BooleanField(
        default=False, help_text="This row becomes the bill-line rate (one per category).",
    )
    is_qty = models.BooleanField(
        default=False, help_text="This row becomes the bill-line quantity (one per category).",
    )
    show_on_bill = models.BooleanField(
        default=False, help_text="Unused. Kept so old snapshots still load.",
    )
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["category", "code"], name="uniq_formula_code_per_category"),
        ]

    def __str__(self):
        return f"{self.category.code}.{self.code} = {self.expression}"


class ProductRateValue(models.Model):
    """Per-product value of a product-scope rate variable (strand, gauge, drawing…)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="rate_values")
    variable = models.ForeignKey(RateVariable, on_delete=models.CASCADE, related_name="product_values")
    value = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0"))

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "variable"], name="uniq_rate_value_per_product_variable"),
        ]

    def __str__(self):
        return f"{self.product.code}.{self.variable.code} = {self.value}"


class BackupRun(models.Model):
    """Every backup attempt is recorded here by backup.sh via the API."""

    class Result(models.TextChoices):
        SUCCESS = "success", "Success (verified)"
        FAILURE = "failure", "Failure"
        NO_PENDRIVE = "no_pendrive", "Pen drive missing"

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=12, choices=Result.choices)
    dump_size_bytes = models.BigIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    pendrive_verified = models.BooleanField(default=False)
    restore_test_passed = models.BooleanField(default=False)
    s3_uploaded = models.BooleanField(default=False)
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.started_at:%Y-%m-%d %H:%M} {self.result}"


class AppNotification(models.Model):
    """In-app feed for automated events (production, dispatch/gate/bill reminders, backup).

    Also pushed to ntfy when STOCKFLOW_NTFY_URL is set. Created via notify.push().
    """

    class Kind(models.TextChoices):
        ENTRY = "entry", "Production entry"
        DISPATCH = "dispatch", "Dispatch"
        BACKUP = "backup", "Backup"
        STOCK = "stock", "Low stock"
        ELECTRICITY = "electricity", "Electricity bill"
        SALARY = "salary", "Salary"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        DEFAULT = "default", "Normal"
        HIGH = "high", "High"
        MAX = "max", "Urgent"

    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.DEFAULT)
    link = models.CharField(max_length=300, blank=True, help_text="Optional in-app path, e.g. /dispatch/12/")
    entity_type = models.CharField(max_length=32, blank=True, default="")
    entity_id = models.CharField(max_length=32, blank=True, default="")
    action = models.CharField(max_length=40, blank=True, default="")
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.title}"


class NotificationPreference(models.Model):
    """Per-user in-app / sound mutes. Push stays on the shared ntfy topic."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notif_preference",
    )
    # {kind: {"in_app": true, "sound": true}}
    channels = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"Notification prefs for {self.user}"


# ------------------------------------------------------------------ security

TRUSTED_DEVICE_DAYS = getattr(settings, "TRUSTED_DEVICE_DAYS", 30)


class TwoFactorDevice(models.Model):
    """Google Authenticator (TOTP) secret for one user. Unconfirmed rows are
    half-finished setups and never count as protection."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="two_factor"
    )
    secret = models.CharField(max_length=64)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    # Highest TOTP counter already accepted — blocks replay of a stolen code.
    last_counter = models.BigIntegerField(default=0)

    def __str__(self):
        state = "on" if self.confirmed_at else "pending"
        return f"2FA {state} for {self.user}"

    @property
    def is_active(self) -> bool:
        return self.confirmed_at is not None


class RecoveryCode(models.Model):
    """One-time code for when the phone with the Authenticator app is gone."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recovery_codes"
    )
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Recovery code for {self.user} ({'used' if self.used_at else 'unused'})"


class TrustedDevice(models.Model):
    """A computer the user ticked "remember this computer" on, so the
    Authenticator code is not asked again until it expires or is revoked."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trusted_devices"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=120, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_used_at"]

    def __str__(self):
        return f"{self.label or 'Device'} — {self.user}"

    @property
    def is_valid(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()

    @classmethod
    def default_expiry(cls):
        return timezone.now() + timedelta(days=TRUSTED_DEVICE_DAYS)


class UserSession(models.Model):
    """Mirror of an active Django session so logins can be listed and revoked.
    Deleting the row (or the session) kicks that browser out."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="active_sessions"
    )
    session_key = models.CharField(max_length=40, unique=True)
    label = models.CharField(max_length=120, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    trusted_device = models.ForeignKey(
        TrustedDevice, on_delete=models.SET_NULL, null=True, blank=True, related_name="sessions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-last_seen_at"]

    def __str__(self):
        return f"{self.user} on {self.label or 'unknown device'}"


class UserAccess(models.Model):
    """Feature / report / notification keys granted to one staff user."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="access_profile",
    )
    keys = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"{self.user} ({len(self.keys)} grants)"


from .expense_models import (  # noqa: E402, F401
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseAudit,
    ExpenseCategory,
    ExpenseLedger,
    ExpenseSource,
    OtherExpense,
    PaymentMethod,
    PaymentStatus,
    SalaryEntry,
    SalesPerson,
)
from .chat_models import ChatUsage  # noqa: E402, F401
