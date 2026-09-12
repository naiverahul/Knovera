from django.db import migrations


def copy_reel_counts(apps, schema_editor):
    from core.returnable import backfill_bill_packing_from_rate

    backfill_bill_packing_from_rate(sync_ledger=True)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0060_ratevariable_is_processing_cost"),
    ]

    operations = [
        migrations.RunPython(copy_reel_counts, noop),
    ]
