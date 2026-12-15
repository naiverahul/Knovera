from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0099_booking_types"),
    ]

    operations = [
        migrations.AddField(
            model_name="bill",
            name="sale_type",
            field=models.CharField(
                choices=[("copper", "Copper Sale"), ("finished", "Finished Sale")],
                db_index=True, default="copper", max_length=8,
                help_text="Copper Sale: packing / weight / rate sheet. Finished Sale: simple qty x rate bill.",
            ),
        ),
    ]
