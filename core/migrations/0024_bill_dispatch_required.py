# Backfill: every bill gets a dispatch slip (before making FK required)

from django.db import migrations


def backfill_bill_dispatches(apps, schema_editor):
    import uuid
    from django.utils import timezone

    Bill = apps.get_model("core", "Bill")
    Dispatch = apps.get_model("core", "Dispatch")
    DispatchLine = apps.get_model("core", "DispatchLine")
    BillLine = apps.get_model("core", "BillLine")

    today = timezone.localdate()
    prefix = f"DS{today:%y%m}"

    for bill in Bill.objects.filter(dispatch__isnull=True).iterator():
        last = (
            Dispatch.objects.filter(slip_no__startswith=prefix)
            .order_by("-slip_no")
            .values_list("slip_no", flat=True)
            .first()
        )
        seq = int(last[len(prefix):]) + 1 if last and last[len(prefix):].isdigit() else 1
        while Dispatch.objects.filter(slip_no=f"{prefix}{seq:04d}").exists():
            seq += 1
        slip_no = f"{prefix}{seq:04d}"
        d = Dispatch.objects.create(
            party_id=bill.party_id,
            transport_name=bill.transporter or "",
            vehicle_number=(bill.vehicle_number or "").upper().replace(" ", "").replace("-", "")[:12],
            status="published",
            slip_no=slip_no,
            qr_token=str(uuid.uuid4()),
            notes=f"Backfill from bill {bill.bill_no}",
            created_by_id=bill.created_by_id,
        )
        for line in BillLine.objects.filter(bill_id=bill.pk, product_id__isnull=False):
            DispatchLine.objects.create(
                dispatch=d,
                product_id=line.product_id,
                units=line.units,
                rate=line.rate,
            )
        Bill.objects.filter(pk=bill.pk).update(dispatch_id=d.pk)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_dispatch_publish_billing"),
    ]

    operations = [
        migrations.RunPython(backfill_bill_dispatches, noop),
    ]
