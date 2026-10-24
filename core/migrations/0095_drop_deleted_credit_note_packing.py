from collections import defaultdict
from decimal import Decimal

from django.db import migrations
from django.db.models import Q


def forwards(apps, schema_editor):
    """Drop packing pairs left by deleted credit notes when they net to zero."""
    PackingTransaction = apps.get_model("core", "PackingTransaction")
    groups = defaultdict(list)
    for row in PackingTransaction.objects.filter(bill__isnull=True).filter(
        Q(note__startswith="Credit note ") | Q(note__startswith="Reverse credit "),
    ):
        number = row.note.split(" ", 2)[2].strip()
        groups[(number, row.party_id, row.packing_material_id)].append(row)
    for rows in groups.values():
        qty = sum((r.quantity for r in rows), Decimal("0"))
        wt = sum((r.actual_weight_kg for r in rows), Decimal("0"))
        if qty == 0 and wt == 0:
            PackingTransaction.objects.filter(pk__in=[r.pk for r in rows]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0094_credit_note_packing_one_row"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
