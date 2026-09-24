from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0073_single_account_packing_rows"),
    ]

    operations = [
        migrations.AddField(
            model_name="emptyreturnline",
            name="actual_weight_kg",
            field=models.DecimalField(decimal_places=3, default=Decimal("0"), max_digits=12),
        ),
    ]
