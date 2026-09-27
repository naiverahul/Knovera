"""Copy each bill row's gross onto the matching dispatch row.

Quantity and stock stay. A slip whose line count or product no longer matches
its bill is left alone. Two lines of one product stay in bill order.
"""

from decimal import Decimal

from django.db import migrations


def forwards(apps, schema_editor):
    from core.models import gross_kg_from_bill_line
    from core.stock import StockQty

    Bill = apps.get_model("core", "Bill")
    DispatchLine = apps.get_model("core", "DispatchLine")
    qty = Decimal("0.001")

    bills = (
        Bill.objects.exclude(dispatch_id=None)
        .exclude(dispatch__status="cancelled")
        .prefetch_related(
            "lines__product__unit",
            "lines__packing_items",
            "dispatch__lines__packing_lines",
        )
    )
    for bill in bills:
        blines = [ln for ln in bill.lines.all() if ln.product_id]
        dlines = list(bill.dispatch.lines.all().order_by("id"))
        if len(blines) != len(dlines):
            continue
        for bline, dline in zip(blines, dlines):
            if bline.product_id != dline.product_id:
                continue
            if not StockQty.is_kg(bline.product):
                continue
            if Decimal(dline.units or 0).quantize(qty) != Decimal(bline.units or 0).quantize(qty):
                continue
            pack_rows = [r for r in bline.packing_items.all() if r.qty and r.qty > 0]
            if pack_rows:
                pack_kg = sum((r.actual_weight_kg or Decimal("0") for r in pack_rows), Decimal("0"))
            else:
                pack_kg = sum(
                    (
                        r.actual_weight_kg or Decimal("0")
                        for r in dline.packing_lines.all()
                        if r.qty and r.qty > 0
                    ),
                    Decimal("0"),
                )
            gross = gross_kg_from_bill_line(bline, pack_kg)
            current = None if dline.weight_kg is None else Decimal(dline.weight_kg).quantize(qty)
            if current != gross:
                DispatchLine.objects.filter(pk=dline.pk).update(weight_kg=gross)


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0079_drop_duplicate_auto_slips"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
