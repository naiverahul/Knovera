from django.db import migrations, models
import django.core.validators
import django.db.models.deletion
from decimal import Decimal


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0054_product_cached_stock_alter_dispatchline_packing_qty_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="CustomerMaterialUsage",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID",
                    ),
                ),
                (
                    "qty",
                    models.DecimalField(
                        decimal_places=4,
                        max_digits=14,
                        validators=[django.core.validators.MinValueValidator(Decimal("0.0001"))],
                    ),
                ),
                (
                    "bill_line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="customer_material_usages",
                        to="core.billline",
                    ),
                ),
                (
                    "product",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="customer_material_usages",
                        to="core.product",
                    ),
                ),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.AddConstraint(
            model_name="customermaterialusage",
            constraint=models.UniqueConstraint(
                fields=("bill_line", "product"),
                name="uniq_customer_material_usage_per_bill_line",
            ),
        ),
    ]
