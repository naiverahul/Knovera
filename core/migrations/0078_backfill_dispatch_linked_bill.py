"""Point old slips at a bill number. Do not move Bill.dispatch.

Rule 1: a real slip already owned by a bill (fetched slip) gets that bill.
Rule 2: a real, non-cancelled slip whose slip number equals exactly one
bill's challan number, same party, gets that bill.
Stub slips stay untouched. Bill.dispatch stays as it is, so a later save
does not create a second stub or post stock again.
"""

from collections import defaultdict

from django.db import migrations

STUB = "Stub for new bill"


def _real(qs):
    return qs.exclude(notes__startswith=STUB)


def forwards(apps, schema_editor):
    Dispatch = apps.get_model("core", "Dispatch")
    Bill = apps.get_model("core", "Bill")

    for bill_id, dispatch_id in (
        Bill.objects.exclude(dispatch_id=None).values_list("id", "dispatch_id")
    ):
        _real(Dispatch.objects.filter(pk=dispatch_id, linked_bill_id=None)).update(
            linked_bill_id=bill_id,
        )

    by_challan = defaultdict(list)
    for bill_id, challan, party_id in Bill.objects.exclude(challan_no="").values_list(
        "id", "challan_no", "party_id",
    ):
        key = (challan or "").strip()
        if key:
            by_challan[key].append((bill_id, party_id))

    pending = _real(
        Dispatch.objects.exclude(status="cancelled")
        .exclude(slip_no="")
        .filter(linked_bill_id=None)
    )
    for slip in pending.iterator():
        hits = by_challan.get((slip.slip_no or "").strip(), [])
        if len(hits) != 1:
            continue
        bill_id, party_id = hits[0]
        if party_id != slip.party_id:
            continue
        Dispatch.objects.filter(pk=slip.pk, linked_bill_id=None).update(
            linked_bill_id=bill_id,
        )


def backwards(apps, schema_editor):
    Dispatch = apps.get_model("core", "Dispatch")
    Bill = apps.get_model("core", "Bill")

    for bill_id, dispatch_id in (
        Bill.objects.exclude(dispatch_id=None).values_list("id", "dispatch_id")
    ):
        Dispatch.objects.filter(pk=dispatch_id, linked_bill_id=bill_id).update(
            linked_bill_id=None,
        )

    for bill_id, challan, party_id in Bill.objects.exclude(challan_no="").values_list(
        "id", "challan_no", "party_id",
    ):
        key = (challan or "").strip()
        if not key:
            continue
        _real(
            Dispatch.objects.filter(
                slip_no=key, party_id=party_id, linked_bill_id=bill_id,
            )
        ).update(linked_bill_id=None)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0077_dispatch_linked_bill"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
