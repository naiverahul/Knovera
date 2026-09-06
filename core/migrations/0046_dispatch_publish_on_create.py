from django.db import migrations, models


def publish_real_slips(apps, schema_editor):
    Dispatch = apps.get_model("core", "Dispatch")
    Dispatch.objects.filter(status="draft").exclude(
        notes__startswith="Stub for new bill",
    ).update(status="published")


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0045_net_weight_is_qty"),
    ]

    operations = [
        migrations.AlterField(
            model_name="dispatch",
            name="status",
            field=models.CharField(
                choices=[
                    ("draft", "Draft"),
                    ("published", "Published"),
                    ("cancelled", "Cancelled"),
                ],
                default="published",
                max_length=10,
            ),
        ),
        migrations.RunPython(publish_real_slips, noop),
    ]
