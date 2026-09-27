"""Show packing for a deleted auto slip on the challan the bill kept."""

from django.db import migrations


def forwards(apps, schema_editor):
    # A deleted slip's packing stays on the ledger as Cancelled.
    # Do not move the issue onto another challan or delete the reversal.
    return None


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0079_drop_duplicate_auto_slips"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
