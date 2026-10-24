from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal

from django.db import migrations
from django.utils import timezone


def _noon(day):
    if day is None:
        return None
    return timezone.make_aware(datetime.combine(day, time(12, 0)), timezone.get_current_timezone())


def forwards(apps, schema_editor):
    """One row per credit note × material, no slip, dated and numbered by the note."""
    PackingTransaction = apps.get_model("core", "PackingTransaction")
    groups = defaultdict(list)
    for row in (
        PackingTransaction.objects.filter(bill__isnull=False, bill__doc_type="CRN")
        .select_related("bill")
        .order_by("id")
    ):
        groups[(row.bill_id, row.packing_material_id)].append(row)
    for rows in groups.values():
        bill = rows[0].bill
        qty = sum((r.quantity for r in rows), Decimal("0"))
        wt = sum((r.actual_weight_kg for r in rows), Decimal("0"))
        if qty == 0 and wt == 0:
            PackingTransaction.objects.filter(pk__in=[r.pk for r in rows]).delete()
            continue
        keep = rows[0]
        PackingTransaction.objects.filter(pk__in=[r.pk for r in rows[1:]]).delete()
        fields = {
            "quantity": qty, "actual_weight_kg": wt,
            "party_id": bill.party_id, "dispatch_id": None,
            "note": f"Credit note {bill.bill_no}",
        }
        when = _noon(bill.bill_date)
        if when is not None:
            fields["created_at"] = when
        PackingTransaction.objects.filter(pk=keep.pk).update(**fields)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0093_credit_note_packing_party"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
