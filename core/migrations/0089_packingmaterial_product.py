import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0088_stockledger_purchase"),
    ]

    operations = [
        migrations.AddField(
            model_name="packingmaterial",
            name="product",
            field=models.ForeignKey(
                blank=True,
                help_text="Product that owns this size's opening reel count. Set once.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="opening_reels",
                to="core.product",
            ),
        ),
    ]
