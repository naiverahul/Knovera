"""Fold packing Adjust rows into the original Issue on each gated slip."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.returnable import fold_dispatch_packing_issues

    fold_dispatch_packing_issues()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0082_equate_dispatch_from_bill"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
