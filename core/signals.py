from django.contrib.auth.signals import user_logged_out
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse

from .models import BackupRun, Bill, Dispatch, StockLedger, UserSession, WeighLine
from .notify import on_dispatch_billed, on_dispatch_cancelled, on_dispatch_gated, on_dispatch_published, push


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
def _dispatch_stash_status(sender, instance: Dispatch, **kwargs):
    """Remember prior gate/cancel so we only fire those events once."""
    if not instance.pk:
        instance._was_gated = False
        instance._was_cancelled = False
        return
    prev = Dispatch.objects.filter(pk=instance.pk).values("gated_at", "status").first()
    instance._was_gated = bool(prev and prev["gated_at"])
    instance._was_cancelled = bool(prev and prev["status"] == Dispatch.Status.CANCELLED)


@receiver(post_save, sender=Dispatch)
def dispatch_notification(sender, instance: Dispatch, created, **kwargs):
    """Publish → gate + bill reminders. First gate → confirmed ping. Cancel closes both."""
    if instance.status == Dispatch.Status.CANCELLED:
        if created or not getattr(instance, "_was_cancelled", False):
            on_dispatch_cancelled(instance)
        return
    if instance.gated_at and not getattr(instance, "_was_gated", True):
        on_dispatch_gated(instance)
        return
    if instance.status == Dispatch.Status.PUBLISHED:
        on_dispatch_published(instance)


@receiver(post_save, sender=Bill)
def bill_closes_create_bill_reminder(sender, instance: Bill, **kwargs):
    on_dispatch_billed(instance.dispatch_id)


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
