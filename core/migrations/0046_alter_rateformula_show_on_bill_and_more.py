from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0045_net_weight_is_qty"),
    ]

    operations = [
        migrations.AlterField(
            model_name="rateformula",
            name="show_on_bill",
            field=models.BooleanField(
                default=False,
                help_text="Unused. Kept so old snapshots still load.",
            ),
        ),
        migrations.AlterField(
            model_name="ratevariable",
            name="show_on_bill",
            field=models.BooleanField(
                default=False,
                help_text="Unused. Kept so old snapshots still load.",
            ),
        ),
    ]
