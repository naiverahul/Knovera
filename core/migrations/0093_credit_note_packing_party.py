from django.db import migrations


def forwards(apps, schema_editor):
    PackingTransaction = apps.get_model("core", "PackingTransaction")
    rows = PackingTransaction.objects.filter(
        bill__isnull=False, bill__doc_type="CRN",
    ).values_list("pk", "party_id", "note", "bill__party_id", "bill__bill_no")
    for pk, party_id, note, bill_party_id, bill_no in list(rows):
        note = note or ""
        if note.startswith("Reverse credit "):
            want_note = f"Reverse credit {bill_no}"
        elif note.startswith("Credit note "):
            want_note = f"Credit note {bill_no}"
        else:
            want_note = note
        if party_id != bill_party_id or note != want_note:
            PackingTransaction.objects.filter(pk=pk).update(
                party_id=bill_party_id, note=want_note,
            )


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0092_auto_adjust_and_opening_cash"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
