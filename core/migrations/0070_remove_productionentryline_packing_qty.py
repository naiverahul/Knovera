from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0069_dispatchpackingline"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="productionentryline",
            name="packing_qty",
        ),
    ]
