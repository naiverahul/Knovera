"""Stock rows follow the purchase voucher date, not the insert stamp."""

import re
from collections import defaultdict

import django.db.models.deletion
from django.db import migrations, models

_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,4}\d+)(?![A-Za-z0-9])")


def link_purchase_stock(apps, schema_editor):
    StockLedger = apps.get_model("core", "StockLedger")
    Purchase = apps.get_model("core", "Purchase")
    by_no = {
        no: pid
        for no, pid in Purchase.objects.values_list("purchase_no", "pk")
        if no
    }
    if not by_no:
        return
    linked = defaultdict(list)
    rows = (
        StockLedger.objects.filter(
            purchase_id__isnull=True,
            reason__in=["raw_purchase", "purchase_return", "adjustment"],
        )
        .exclude(note="")
        .values_list("pk", "note")
        .iterator(chunk_size=2000)
    )
    for pk, note in rows:
        for token in _TOKEN.findall(note or ""):
            pid = by_no.get(token)
            if pid is None:
                continue
            linked[pid].append(pk)
            break
    for pid, ids in linked.items():
        for start in range(0, len(ids), 500):
            StockLedger.objects.filter(pk__in=ids[start:start + 500]).update(purchase_id=pid)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0087_production_reel_and_reel_size"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockledger",
            name="purchase",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="stock_rows",
                to="core.purchase",
            ),
        ),
        migrations.RunPython(link_purchase_stock, migrations.RunPython.noop),
    ]
