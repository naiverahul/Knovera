import django.core.validators
import django.db.models.deletion
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0068_remove_productcategory_packing_gate"),
    ]

    operations = [
        migrations.CreateModel(
            name="DispatchPackingLine",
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
                ("actual_weight_kg", models.DecimalField(decimal_places=3, default=Decimal("0"), max_digits=12)),
                (
                    "dispatch_line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="packing_lines",
                        to="core.dispatchline",
                    ),
                ),
                (
                    "packing_material",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="dispatch_lines",
                        to="core.packingmaterial",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="dispatchpackingline",
            constraint=models.UniqueConstraint(
                fields=("dispatch_line", "packing_material"),
                name="uniq_dispatch_packing_line_material",
            ),
        ),
        migrations.RemoveField(
            model_name="dispatchline",
            name="packing_qty",
        ),
    ]
