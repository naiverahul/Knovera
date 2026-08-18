# Make Bill.dispatch required + PROTECT

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0024_bill_dispatch_required"),
    ]

    operations = [
        migrations.AlterField(
            model_name="bill",
            name="dispatch",
            field=models.OneToOneField(
                help_text="Required. Created from challan or auto-created when saving a blank bill.",
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bill",
                to="core.dispatch",
            ),
        ),
    ]
