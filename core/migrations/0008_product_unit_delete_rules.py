from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0007_product_standard_customised"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="unit",
            field=models.CharField(
                blank=True,
                default="NOS",
                help_text="Unit of measure, e.g. NOS, KG, MTR, BOX.",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="product",
            name="unit_weight_kg",
            field=models.DecimalField(
                blank=True,
                decimal_places=3,
                help_text="Optional nominal weight of one unit (kg).",
                max_digits=10,
                null=True,
            ),
        ),
    ]
