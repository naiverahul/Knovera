from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0053_booking_mode_material_processing"),
    ]

    operations = [
        migrations.AddField(
            model_name="productionentryline",
            name="remarks",
            field=models.CharField(blank=True, max_length=200),
        ),
    ]
