from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0043_mobile_notifications"),
    ]

    operations = [
        migrations.AddField(
            model_name="rateformula",
            name="is_qty",
            field=models.BooleanField(
                default=False,
                help_text="This row becomes the bill-line quantity (one per category).",
            ),
        ),
    ]
