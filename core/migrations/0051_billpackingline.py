import json
from decimal import Decimal, InvalidOperation

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def _qty(value):
    if value in (None, "", False):
        return Decimal("0")
    try:
        q = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")
    return q if q > 0 else Decimal("0")


def _normalize(raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for code, value in raw.items():
        key = str(code or "").strip().lower()
        qty = _qty(value)
        if key and qty > 0:
            out[key] = qty
    return out


def copy_existing_packing(apps, schema_editor):
    """Keep live packing counts when the ledger source moves off rate_calc."""
    Bill = apps.get_model("core", "Bill")
    BillLine = apps.get_model("core", "BillLine")
    BillPackingLine = apps.get_model("core", "BillPackingLine")
    DispatchLine = apps.get_model("core", "DispatchLine")
    PackagingType = apps.get_model("core", "PackagingType")
    RateVariable = apps.get_model("core", "RateVariable")

    types = {t.code: t for t in PackagingType.objects.all()}
    types_by_id = {t.pk: t for t in types.values()}
    var_map = {}
    for var in RateVariable.objects.exclude(packaging_type_id=None):
        var_map[(var.category_id, var.code)] = var.packaging_type_id
    rate_qty = {t.rate_qty_code: t for t in types.values() if t.rate_qty_code}

    def from_rate_calc(line):
        rc = line.rate_calc or {}
        if isinstance(rc, str):
            try:
                rc = json.loads(rc)
            except ValueError:
                rc = {}
        if not isinstance(rc, dict):
            return {}
        inputs = rc.get("inputs") or {}
        cat_id = rc.get("category")
        out = {}
        for code, val in (inputs or {}).items():
            qty = _qty(val)
            if qty <= 0:
                continue
            tid = var_map.get((cat_id, code))
            ptype = types_by_id.get(tid) if tid else rate_qty.get(code)
            if ptype is not None:
                out[ptype.code] = qty
        return out

    def pair_lines(bill):
        dlines = list(DispatchLine.objects.filter(dispatch_id=bill.dispatch_id).order_by("id")) if bill.dispatch_id else []
        blines = list(
            BillLine.objects.filter(bill=bill, product_id__isnull=False).order_by("sort_order", "id")
        )
        if len(dlines) == len(blines):
            return list(zip(blines, dlines))
        unused = set(range(len(dlines)))
        pairs = []
        for bline in blines:
            idx = next((i for i in unused if dlines[i].product_id == bline.product_id), None)
            if idx is None:
                pairs.append((bline, None))
                continue
            unused.discard(idx)
            pairs.append((bline, dlines[idx]))
        return pairs

    to_create = []
    for bill in Bill.objects.all().iterator():
        for bline, dline in pair_lines(bill):
            qty_map = _normalize(getattr(dline, "packing_qty", None) or {}) if dline is not None else {}
            if not qty_map:
                qty_map = from_rate_calc(bline)
            seen = set()
            for code, qty in qty_map.items():
                ptype = types.get(code)
                if ptype is None or ptype.pk in seen:
                    continue
                seen.add(ptype.pk)
                to_create.append(BillPackingLine(
                    bill_id=bill.pk,
                    bill_line_id=bline.pk,
                    packaging_type_id=ptype.pk,
                    qty=qty,
                ))
    if to_create:
        BillPackingLine.objects.bulk_create(to_create)


def drop_copied_packing(apps, schema_editor):
    BillPackingLine = apps.get_model("core", "BillPackingLine")
    BillPackingLine.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0050_packing_material_variables"),
    ]

    operations = [
        migrations.CreateModel(
            name="BillPackingLine",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "qty",
                    models.DecimalField(
                        decimal_places=3,
                        max_digits=12,
                        validators=[django.core.validators.MinValueValidator(Decimal("0.001"))],
                    ),
                ),
                ("bill", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="packing_lines", to="core.bill")),
                ("bill_line", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="packing_items", to="core.billline")),
                (
                    "packaging_type",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="bill_packing_rows",
                        to="core.packagingtype",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="billpackingline",
            constraint=models.UniqueConstraint(
                fields=("bill_line", "packaging_type"),
                name="uniq_packing_type_per_bill_line",
            ),
        ),
        migrations.RunPython(copy_existing_packing, drop_copied_packing),
        migrations.AlterField(
            model_name="packagingtype",
            name="rate_qty_code",
            field=models.SlugField(
                blank=True,
                help_text="Optional. Fallback rate-sheet input to seed from bill packing qty.",
                max_length=40,
            ),
        ),
        migrations.AlterField(
            model_name="ratevariable",
            name="packaging_type",
            field=models.ForeignKey(
                blank=True,
                help_text="Optional. Seed this input from bill packing qty for tare. Ledger counts come from bill packing rows.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="rate_variables",
                to="core.packagingtype",
            ),
        ),
    ]
