"""Rewrite owned slips from their bills. Stock follows the billed net."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.models import Bill

    Bill.equate_owned_slips()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0080_relink_dispatch_gross_from_bill"),
        ("core", "0081_reattach_packing_to_real_slip"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
