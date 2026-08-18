# Generated manually for dispatch publish/billing split

from django.db import migrations, models


def remap_status(apps, schema_editor):
    Dispatch = apps.get_model("core", "Dispatch")
    # Old: gated / billed → published. draft / cancelled unchanged.
    Dispatch.objects.filter(status="gated").update(status="published")
    Dispatch.objects.filter(status="billed").update(status="published")


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0022_dispatch_gate_confirm_method"),
    ]

    operations = [
        migrations.RunPython(remap_status, noop),
        migrations.AlterField(
            model_name="dispatch",
            name="status",
            field=models.CharField(
                choices=[
                    ("draft", "Draft"),
                    ("published", "Published"),
                    ("cancelled", "Cancelled"),
                ],
                default="draft",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="dispatch",
            name="transport_name",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AlterField(
            model_name="dispatch",
            name="vehicle_number",
            field=models.CharField(blank=True, default="", max_length=12),
        ),
        migrations.AlterField(
            model_name="dispatch",
            name="gate_confirm_method",
            field=models.CharField(
                blank=True,
                choices=[
                    ("qr", "QR code"),
                    ("slip_no", "Typed slip number"),
                    ("bill", "Auto from bill"),
                ],
                default="",
                help_text="How the gate confirmed this slip (set on first successful gate).",
                max_length=10,
            ),
        ),
    ]
