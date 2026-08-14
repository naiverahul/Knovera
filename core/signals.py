from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import BackupRun, Dispatch, WeighLine
from .notify import push


@receiver(post_save, sender=WeighLine)
def weigh_line_notification(sender, instance: WeighLine, created, **kwargs):
    if not created:
        return
    batch = instance.batch
    push(
        "entry",
        f"Entry: {batch.product.name}",
        f"{instance.units} units, {instance.weight_kg} kg "
        f"({instance.entry_mode}) — batch #{batch.pk}, total {batch.total_units} units",
    )


@receiver(post_save, sender=Dispatch)
def dispatch_notification(sender, instance: Dispatch, created, **kwargs):
    if instance.status == Dispatch.Status.GATED and instance.gated_at:
        push(
            "dispatch",
            f"Dispatched: {instance.party.name}",
            f"Slip {instance.slip_no}, vehicle {instance.vehicle_number}, "
            f"transport {instance.transport_name}",
        )


@receiver(post_save, sender=BackupRun)
def backup_notification(sender, instance: BackupRun, created, **kwargs):
    if not created:
        return
    if instance.result == BackupRun.Result.SUCCESS:
        size_mb = (instance.dump_size_bytes or 0) / 1e6
        push("backup", "Backup OK (verified)", f"{size_mb:.1f} MB, restore test passed", "low")
    elif instance.result == BackupRun.Result.NO_PENDRIVE:
        push("backup", "Insert backup pen drive", "Nightly backup ran but no STOCKBAK drive was found.", "high")
    else:
        push("backup", "BACKUP FAILED", instance.detail[:500] or "See server logs.", "max")
