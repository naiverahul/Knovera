"""Show packing for a deleted auto slip on the challan the bill kept."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.returnable import reattach_orphan_issues_to_real_slip

    reattach_orphan_issues_to_real_slip()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0080_relink_dispatch_gross_from_bill"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
