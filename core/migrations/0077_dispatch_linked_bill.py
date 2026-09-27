from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0076_product_goods_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="dispatch",
            name="linked_bill",
            field=models.ForeignKey(
                blank=True,
                help_text="Bill number this slip is billed under. Does not copy slip lines onto the bill.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="linked_slips",
                to="core.bill",
            ),
        ),
    ]
