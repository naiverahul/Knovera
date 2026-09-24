"""Collapse the old two-row packing ledger into one physical factory row.

Old shape: every movement wrote a plant row (party=null) and a mirrored
customer row (party set). The customer side is not a stock account — drop it
and keep the party as a reference on the surviving factory row.
"""

from django.db import migrations


def collapse(apps, schema_editor):
    PackingTransaction = apps.get_model("core", "PackingTransaction")
    PackingTransaction.objects.filter(party__isnull=False).delete()
    for row in PackingTransaction.objects.select_related(
        "dispatch", "empty_return", "bill",
    ):
        source = row.dispatch or row.empty_return or row.bill
        if source is not None and source.party_id:
            row.party_id = source.party_id
            row.save(update_fields=["party"])


class Migration(migrations.Migration):

    dependencies = [("core", "0072_packingtransaction_bill")]

    operations = [migrations.RunPython(collapse, migrations.RunPython.noop)]
