from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0089_packingmaterial_product"),
    ]

    operations = [
        migrations.AddField(
            model_name="bill",
            name="reel_return",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Credit note only. empty = empty reel plus residual copper. full = packed reel on the product.",
                max_length=8,
            ),
        ),
    ]
