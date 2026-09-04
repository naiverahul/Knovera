from django.db import migrations


def tick_net_weight_qty(apps, schema_editor):
    RateFormula = apps.get_model("core", "RateFormula")
    RateFormula.objects.filter(code="net_weight", is_rate=False).update(is_qty=True)


def untick_net_weight_qty(apps, schema_editor):
    RateFormula = apps.get_model("core", "RateFormula")
    RateFormula.objects.filter(code="net_weight").update(is_qty=False)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0044_rateformula_is_qty"),
    ]

    operations = [
        migrations.RunPython(tick_net_weight_qty, untick_net_weight_qty),
    ]
