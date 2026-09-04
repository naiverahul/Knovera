from django.contrib.auth.signals import user_logged_out
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse

from .models import BackupRun, Dispatch, StockLedger, UserSession, WeighLine
from .notify import push


@receiver(user_logged_out)
def drop_session_record(sender, request, user, **kwargs):
    """Keep the Devices screen honest when someone logs out normally."""
    if not user or not request or not request.session.session_key:
        return
    UserSession.objects.filter(session_key=request.session.session_key).delete()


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
        link=reverse("production-list"),
        entity_type="product",
        entity_id=str(batch.product_id),
        action="VIEW_PRODUCTION",
    )


@receiver(pre_save, sender=Dispatch)
def _dispatch_stash_gated(sender, instance: Dispatch, **kwargs):
    """Remember prior gated_at so we only notify on the first gate."""
    if not instance.pk:
        instance._was_gated = False
        return
    instance._was_gated = Dispatch.objects.filter(pk=instance.pk, gated_at__isnull=False).exists()


@receiver(post_save, sender=Dispatch)
def dispatch_notification(sender, instance: Dispatch, created, **kwargs):
    if getattr(instance, "_was_gated", True):
        return
    if not instance.gated_at or instance.status != Dispatch.Status.PUBLISHED:
        return
    push(
        "dispatch",
        f"Dispatched: {instance.party.name}",
        f"Slip {instance.slip_no}, vehicle {instance.vehicle_number or '—'}, "
        f"transport {instance.transport_name or '—'}",
        link=reverse("dispatch-detail", args=[instance.pk]),
        entity_type="dispatch",
        entity_id=str(instance.pk),
        action="VIEW_DISPATCH",
    )


@receiver(post_save, sender=BackupRun)
def backup_notification(sender, instance: BackupRun, created, **kwargs):
    if not created:
        return
    link = reverse("report-backups")
    if instance.result == BackupRun.Result.SUCCESS:
        size_mb = (instance.dump_size_bytes or 0) / 1e6
        push("backup", "Backup OK (verified)", f"{size_mb:.1f} MB, restore test passed", "low", link=link)
    elif instance.result == BackupRun.Result.NO_PENDRIVE:
        push(
            "backup",
            "Insert backup pen drive",
            "Nightly backup ran but no STOCKBAK drive was found.",
            "high",
            link=link,
        )
    else:
        push("backup", "BACKUP FAILED", instance.detail[:500] or "See server logs.", "max", link=link)


@receiver(post_save, sender=StockLedger)
def low_stock_notification(sender, instance: StockLedger, created, **kwargs):
    """Alert once per product while balance stays under CompanyProfile threshold."""
    if not created or (instance.delta_units >= 0 and instance.delta_kg >= 0):
        return
    from decimal import Decimal

    from .costing import latest_purchase_rate
    from .models import AppNotification, CompanyProfile

    threshold = CompanyProfile.get().low_stock_threshold or Decimal("0")
    if threshold <= 0:
        return
    product = instance.product
    on_hand = product.on_hand
    if on_hand >= threshold:
        return
    # Suppress duplicate while still below threshold (one open alert per product).
    open_alert = AppNotification.objects.filter(
        kind=AppNotification.Kind.STOCK,
        is_read=False,
        link=reverse("product-price-history", args=[product.pk]),
    ).exists()
    if open_alert:
        return
    last = latest_purchase_rate(product)
    last_txt = f"₹{last}" if last is not None else "no purchase rate yet"
    unit = product.unit.code if product.unit_id else "u"
    push(
        "stock",
        f"Low stock: {product.code}",
        f"{product.name} on hand {on_hand} {unit} (alert below {threshold}). "
        f"Latest buy rate {last_txt}.",
        "high",
        link=reverse("product-price-history", args=[product.pk]),
        entity_type="product",
        entity_id=str(product.pk),
        action="VIEW_STOCK",
    )
