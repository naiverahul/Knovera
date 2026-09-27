"""One bill must not keep both a real challan and an auto slip."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.views import remove_auto_slips_beside_linked_challans

    remove_auto_slips_beside_linked_challans()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0078_backfill_dispatch_linked_bill"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
