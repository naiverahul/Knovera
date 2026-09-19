from django.db import migrations


def copy_reel_counts(apps, schema_editor):
    # Historical no-op: bill packing is a dispatch snapshot (Phase 6), not a rate backfill.
    pass


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0060_ratevariable_is_processing_cost"),
    ]

    operations = [
        migrations.RunPython(copy_reel_counts, noop),
    ]
