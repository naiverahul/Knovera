from decimal import Decimal

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0074_emptyreturnline_actual_weight_kg"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseline",
            name="packing_material",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="purchase_lines",
                to="core.packingmaterial",
            ),
        ),
        migrations.AddField(
            model_name="purchaseline",
            name="actual_weight_kg",
            field=models.DecimalField(
                decimal_places=3, default=Decimal("0"), max_digits=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="purchaseline",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(product__isnull=True)
                    | models.Q(packing_material__isnull=True)
                ),
                name="purchaseline_product_xor_packing",
            ),
        ),
    ]
