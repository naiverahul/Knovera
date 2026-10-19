from django.contrib.auth.signals import user_logged_out
from django.db.models import F
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse

from .models import (
    BackupRun, Bill, Booking, BookingMaterial, CompanyProfile, CustomerMaterialUsage,
    Dispatch, PartyVoucher, PartyVoucherLine, Product, ProductRateValue, Purchase,
    StockLedger, UserSession, WeighLine,
)
from . import auto_adjust
from .notify import on_dispatch_billed, on_dispatch_cancelled, on_dispatch_gated, on_dispatch_published, push
from .party_balance import (
    BILL_LEDGER_FIELDS, PURCHASE_LEDGER_FIELDS, VOUCHER_LEDGER_FIELDS,
    VOUCHER_LINE_LEDGER_FIELDS, ledger_fields_changed, touch_parties,
)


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


@receiver(pre_save, sender=Bill)
def _bill_stash_ledger(sender, instance: Bill, **kwargs):
    instance._ledger_prev = None
    if instance.pk:
        instance._ledger_prev = (
            Bill.objects.filter(pk=instance.pk).values("party_id", "bill_date").first()
        )


@receiver(post_save, sender=Bill)
def bill_closes_create_bill_reminder(sender, instance: Bill, **kwargs):
    on_dispatch_billed(instance.dispatch_id)


@receiver(post_save, sender=Bill)
def bill_refresh_party_balance(sender, instance: Bill, **kwargs):
    if not ledger_fields_changed(kwargs.get("update_fields"), BILL_LEDGER_FIELDS):
        return
    prev = getattr(instance, "_ledger_prev", None)
    dates = [instance.bill_date]
    pids = [instance.party_id]
    if prev:
        pids.append(prev.get("party_id"))
        dates.append(prev.get("bill_date"))
    dates = [d for d in dates if d]
    touch_parties(*pids, invalidate_from=min(dates) if dates else None)
    auto_adjust.schedule(*pids)


@receiver(post_delete, sender=Bill)
def bill_delete_refresh_party_balance(sender, instance: Bill, **kwargs):
    touch_parties(instance.party_id, invalidate_from=instance.bill_date)
    auto_adjust.schedule(instance.party_id)


@receiver(pre_save, sender=Purchase)
def _purchase_stash_ledger(sender, instance: Purchase, **kwargs):
    instance._ledger_prev = None
    if instance.pk:
        instance._ledger_prev = (
            Purchase.objects.filter(pk=instance.pk).values("party_id", "purchase_date").first()
        )


@receiver(post_save, sender=Purchase)
def purchase_refresh_party_balance(sender, instance: Purchase, **kwargs):
    if not ledger_fields_changed(kwargs.get("update_fields"), PURCHASE_LEDGER_FIELDS):
        return
    prev = getattr(instance, "_ledger_prev", None)
    dates = [instance.purchase_date]
    pids = [instance.party_id]
    if prev:
        pids.append(prev.get("party_id"))
        dates.append(prev.get("purchase_date"))
    dates = [d for d in dates if d]
    touch_parties(*pids, invalidate_from=min(dates) if dates else None)
    auto_adjust.schedule(*pids)


@receiver(post_delete, sender=Purchase)
def purchase_delete_refresh_party_balance(sender, instance: Purchase, **kwargs):
    touch_parties(instance.party_id, invalidate_from=instance.purchase_date)
    auto_adjust.schedule(instance.party_id)


@receiver(pre_save, sender=PartyVoucher)
def _voucher_stash_ledger(sender, instance: PartyVoucher, **kwargs):
    instance._ledger_prev = None
    if instance.pk:
        instance._ledger_prev = (
            PartyVoucher.objects.filter(pk=instance.pk)
            .values("party_id", "voucher_date")
            .first()
        )


@receiver(post_save, sender=PartyVoucher)
def voucher_refresh_party_balance(sender, instance: PartyVoucher, **kwargs):
    if not ledger_fields_changed(kwargs.get("update_fields"), VOUCHER_LEDGER_FIELDS):
        return
    prev = getattr(instance, "_ledger_prev", None)
    dates = [instance.voucher_date]
    pids = [instance.party_id]
    if prev:
        pids.append(prev.get("party_id"))
        dates.append(prev.get("voucher_date"))
    dates = [d for d in dates if d]
    touch_parties(*pids, invalidate_from=min(dates) if dates else None)


@receiver(post_delete, sender=PartyVoucher)
def voucher_delete_refresh_party_balance(sender, instance: PartyVoucher, **kwargs):
    touch_parties(instance.party_id, invalidate_from=instance.voucher_date)


@receiver(pre_save, sender=PartyVoucherLine)
def _voucher_line_stash_ledger(sender, instance: PartyVoucherLine, **kwargs):
    instance._ledger_prev = None
    if instance.pk:
        instance._ledger_prev = (
            PartyVoucherLine.objects.filter(pk=instance.pk).values("party_id").first()
        )


@receiver(post_save, sender=PartyVoucherLine)
def voucher_line_refresh_party_balance(sender, instance: PartyVoucherLine, **kwargs):
    if not ledger_fields_changed(kwargs.get("update_fields"), VOUCHER_LINE_LEDGER_FIELDS):
        return
    prev = getattr(instance, "_ledger_prev", None)
    pids = [instance.party_id]
    if prev:
        pids.append(prev.get("party_id"))
    vdate = None
    if instance.voucher_id:
        vdate = instance.voucher.voucher_date
    touch_parties(*pids, invalidate_from=vdate)


@receiver(post_delete, sender=PartyVoucherLine)
def voucher_line_delete_refresh_party_balance(sender, instance: PartyVoucherLine, **kwargs):
    vdate = None
    voucher_id = instance.voucher_id
    if voucher_id:
        vdate = (
            PartyVoucher.objects.filter(pk=voucher_id).values_list("voucher_date", flat=True).first()
        )
    touch_parties(instance.party_id, invalidate_from=vdate)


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


@receiver(pre_save, sender=StockLedger)
def stock_ledger_remember_old_qty(sender, instance: StockLedger, **kwargs):
    """Stash prior on-hand contribution so edits can apply a cache diff."""
    instance._cached_stock_old_qty = None
    if not instance.pk:
        return
    try:
        old = StockLedger.objects.select_related("product", "product__unit").get(pk=instance.pk)
    except StockLedger.DoesNotExist:
        return
    from .stock import StockQty

    instance._cached_stock_old_qty = StockQty.from_deltas(
        old.product, old.delta_units, old.delta_kg
    )


@receiver(post_save, sender=StockLedger)
def stock_ledger_bump_cached_stock(sender, instance: StockLedger, created, **kwargs):
    """Keep Product.cached_stock aligned with ledger creates and in-place edits.

    Normal path is append-only (creates). Migrate/admin paths may edit deltas;
    apply new−old so the cache stays equal to stock_qty without a full rebuild.
    """
    from .stock import StockQty

    new_qty = StockQty.from_deltas(instance.product, instance.delta_units, instance.delta_kg)
    if created:
        delta = new_qty
    else:
        old_qty = getattr(instance, "_cached_stock_old_qty", None)
        if old_qty is None:
            return
        delta = new_qty - old_qty
    if delta:
        Product.objects.filter(pk=instance.product_id).update(
            cached_stock=F("cached_stock") + delta
        )


@receiver(post_delete, sender=StockLedger)
def stock_ledger_unbump_cached_stock(sender, instance: StockLedger, **kwargs):
    """Reverse a deleted ledger row's contribution to Product.cached_stock."""
    from .stock import StockQty

    delta = StockQty.from_deltas(instance.product, instance.delta_units, instance.delta_kg)
    if delta:
        Product.objects.filter(pk=instance.product_id).update(
            cached_stock=F("cached_stock") - delta
        )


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
    on_hand = product.cached_stock if product.cached_stock is not None else Decimal("0")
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


def _bump_dashboard(**kwargs):
    from . import hot_cache
    hot_cache.bump_dashboard()


def _bump_booking(**kwargs):
    from . import hot_cache
    hot_cache.bump_booking()


for _model in (StockLedger, Bill, Purchase, Dispatch, BackupRun, CompanyProfile, Product):
    post_save.connect(_bump_dashboard, sender=_model, weak=False)
    post_delete.connect(_bump_dashboard, sender=_model, weak=False)

for _model in (PartyVoucher, PartyVoucherLine):
    post_save.connect(_bump_dashboard, sender=_model, weak=False)
    post_delete.connect(_bump_dashboard, sender=_model, weak=False)

for _model in (Booking, BookingMaterial, CustomerMaterialUsage):
    post_save.connect(_bump_booking, sender=_model, weak=False)
    post_delete.connect(_bump_booking, sender=_model, weak=False)

# Bills also change customer material usage / standing draws.
post_save.connect(_bump_booking, sender=Bill, weak=False)
post_delete.connect(_bump_booking, sender=Bill, weak=False)
post_save.connect(_bump_booking, sender=Purchase, weak=False)
post_delete.connect(_bump_booking, sender=Purchase, weak=False)


@receiver(post_save, sender=ProductRateValue)
@receiver(post_delete, sender=ProductRateValue)
def rate_eval_bump_product(sender, instance: ProductRateValue, **kwargs):
    from . import rate_eval_cache
    rate_eval_cache.bump_product(instance.product_id)

