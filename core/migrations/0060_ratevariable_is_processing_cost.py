from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0059_productionentryline_packing_qty_and_more"),
        ("core", "0055_customermaterialusage"),
    ]

    operations = [
        migrations.AddField(
            model_name="ratevariable",
            name="is_processing_cost",
            field=models.BooleanField(
                default=False,
                help_text="Show this input as Processing / Drawing Rate in detailed reports.",
            ),
        ),
    ]
