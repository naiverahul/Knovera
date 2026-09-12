"""Backfill Product.cached_stock from the authoritative StockLedger.

Same math as Product.stock_qty: weight SKUs sum delta_kg (units fallback when
kg==0), everything else sums delta_units. Products with no ledger rows keep the
default 0. Two grouped aggregates + batched writes — no per-product query, no
long table lock beyond the field add already applied.
"""
from decimal import Decimal

from django.db import migrations, models
from django.db.models import Case, F, Sum, When


def backfill(apps, schema_editor):
    Product = apps.get_model("core", "Product")
    StockLedger = apps.get_model("core", "StockLedger")

    dec = models.DecimalField(max_digits=14, decimal_places=3)
    totals = {}

    # Non-weight (and unit-less) SKUs: on-hand = sum(delta_units).
    non_weight = (
        StockLedger.objects.filter(
            models.Q(product__unit__isnull=True)
            | models.Q(product__unit__is_weight=False)
        )
        .values("product_id")
        .annotate(s=Sum("delta_units"))
    )
    for row in non_weight.iterator(chunk_size=2000):
        totals[row["product_id"]] = row["s"] or Decimal("0")

    # Weight SKUs: on-hand = sum(kg, falling back to units when kg==0).
    weight_expr = Case(
        When(delta_kg=Decimal("0"), then=F("delta_units")),
        default=F("delta_kg"),
        output_field=dec,
    )
    weight = (
        StockLedger.objects.filter(product__unit__is_weight=True)
        .values("product_id")
        .annotate(s=Sum(weight_expr))
    )
    for row in weight.iterator(chunk_size=2000):
        totals[row["product_id"]] = row["s"] or Decimal("0")

    to_update = []
    for product in Product.objects.only("id", "cached_stock").iterator(chunk_size=2000):
        val = totals.get(product.id, Decimal("0"))
        if product.cached_stock != val:
            product.cached_stock = val
            to_update.append(product)
        if len(to_update) >= 1000:
            Product.objects.bulk_update(to_update, ["cached_stock"])
            to_update.clear()
    if to_update:
        Product.objects.bulk_update(to_update, ["cached_stock"])


def noop(apps, schema_editor):
    # cached_stock is a pure projection; nothing to undo on reverse.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0054_product_cached_stock_alter_dispatchline_packing_qty_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill, noop),
    ]
