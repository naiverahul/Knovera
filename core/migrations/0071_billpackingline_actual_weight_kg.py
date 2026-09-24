from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0070_remove_productionentryline_packing_qty"),
    ]

    operations = [
        migrations.AddField(
            model_name="billpackingline",
            name="actual_weight_kg",
            field=models.DecimalField(decimal_places=3, default=Decimal("0"), max_digits=12),
        ),
    ]
