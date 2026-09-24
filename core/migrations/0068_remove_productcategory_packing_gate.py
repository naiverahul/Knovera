from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0067_packingtransaction"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="productcategory",
            name="packaging_types",
        ),
        migrations.RemoveField(
            model_name="productcategory",
            name="tracks_returnable_packaging",
        ),
    ]
