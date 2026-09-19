from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0065_billformat_non_gst_alter_returnableledger_reason"),
    ]

    operations = [
        migrations.RenameModel(
            old_name="PackagingType",
            new_name="PackingMaterial",
        ),
        migrations.RemoveField(
            model_name="packingmaterial",
            name="tare_kg",
        ),
        migrations.RemoveField(
            model_name="packingmaterial",
            name="rate_qty_code",
        ),
    ]
