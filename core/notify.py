"""Push notifications: in-app feed + optional self-hosted ntfy.

Fire-and-forget for ntfy: a failed push must never block a weigh or a gate scan.
In-app rows always persist (even when NTFY_BASE_URL is empty).
Topics: <prefix>-entry, <prefix>-dispatch, <prefix>-backup, <prefix>-stock,
        <prefix>-electricity, <prefix>-salary.
"""

import logging
import threading

import requests
from django.conf import settings

log = logging.getLogger(__name__)


def _post(topic: str, title: str, message: str, priority: str = "default") -> None:
    base = settings.NTFY_BASE_URL.rstrip("/")
    headers = {"Title": title, "Priority": priority}
    if settings.NTFY_AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {settings.NTFY_AUTH_TOKEN}"
    try:
        requests.post(f"{base}/{topic}", data=message.encode(), headers=headers, timeout=5)
    except requests.RequestException:
        log.warning("ntfy push failed for topic %s", topic, exc_info=True)


KIND_ACTION = {
    "entry": "VIEW_PRODUCTION",
    "dispatch": "VIEW_DISPATCH",
    "backup": "VIEW_BACKUP",
    "stock": "VIEW_STOCK",
    "electricity": "VIEW_EXPENSE",
    "salary": "VIEW_EXPENSE",
}

ACTION_CONFIRM_GATE = "CONFIRM_GATE"
ACTION_CREATE_BILL = "CREATE_BILL"
ACTION_VIEW_DISPATCH = "VIEW_DISPATCH"


def _record(
    kind: str,
    title: str,
    message: str,
    priority: str,
    link: str,
    entity_type: str = "",
    entity_id: str = "",
    action: str = "",
) -> None:
    from .models import AppNotification

    try:
        AppNotification.objects.create(
            kind=kind,
            title=title[:200],
            message=message or "",
            priority=priority if priority in AppNotification.Priority.values else AppNotification.Priority.DEFAULT,
            link=(link or "")[:300],
            entity_type=(entity_type or "")[:32],
            entity_id=str(entity_id or "")[:32],
            action=(action or KIND_ACTION.get(kind, ""))[:40],
        )
    except Exception:
        log.warning("in-app notification save failed for kind %s", kind, exc_info=True)


def push(
    kind: str,
    title: str,
    message: str,
    priority: str = "default",
    link: str = "",
    *,
    entity_type: str = "",
    entity_id: str = "",
    action: str = "",
) -> None:
    """kind: entry | dispatch | backup | stock | electricity | salary. Always writes AppNotification; ntfy if configured."""
    _record(kind, title, message, priority, link, entity_type=entity_type, entity_id=entity_id, action=action)
    if not settings.NTFY_BASE_URL:
        return
    topic = f"{settings.NTFY_TOPIC_PREFIX}-{kind}"
    threading.Thread(target=_post, args=(topic, title, message, priority), daemon=True).start()


def close_open(*, kind: str, entity_id: str, action: str, entity_type: str = "dispatch") -> None:
    """Mark matching unread reminders done so they stop nagging."""
    from .models import AppNotification

    AppNotification.objects.filter(
        kind=kind,
        entity_type=entity_type,
        entity_id=str(entity_id),
        action=action,
        is_read=False,
    ).update(is_read=True)


def _open_exists(*, kind: str, entity_id: str, action: str) -> bool:
    from .models import AppNotification

    return AppNotification.objects.filter(
        kind=kind, entity_id=str(entity_id), action=action, is_read=False,
    ).exists()


def remind_confirm_gate(dispatch) -> None:
    """Open reminder until the slip is gated (QR or typed slip no)."""
    from django.urls import reverse

    from .models import Dispatch

    if dispatch.status != Dispatch.Status.PUBLISHED or dispatch.gated_at:
        return
    eid = str(dispatch.pk)
    if _open_exists(kind="dispatch", entity_id=eid, action=ACTION_CONFIRM_GATE):
        return
    push(
        "dispatch",
        f"Confirm gate: {dispatch.slip_no}",
        f"{dispatch.party.name}, vehicle {dispatch.vehicle_number or '—'} — "
        f"scan QR or type slip number",
        "high",
        link=reverse("gate-scan-page"),
        entity_type="dispatch",
        entity_id=eid,
        action=ACTION_CONFIRM_GATE,
    )


def remind_create_bill(dispatch) -> None:
    """Open reminder until the slip is billed."""
    from django.urls import reverse

    from .models import Bill, Dispatch

    if dispatch.status != Dispatch.Status.PUBLISHED:
        return
    if dispatch.linked_bill_id or Bill.objects.filter(dispatch_id=dispatch.pk).exists():
        return
    eid = str(dispatch.pk)
    if _open_exists(kind="dispatch", entity_id=eid, action=ACTION_CREATE_BILL):
        return
    push(
        "dispatch",
        f"Link bill: {dispatch.slip_no}",
        f"{dispatch.party.name} is unbilled — bill it and link this slip",
        "high",
        link=reverse("bill-new") + f"?source=blank&slip={dispatch.pk}",
        entity_type="dispatch",
        entity_id=eid,
        action=ACTION_CREATE_BILL,
    )


def on_dispatch_published(dispatch) -> None:
    remind_confirm_gate(dispatch)
    remind_create_bill(dispatch)


def on_dispatch_gated(dispatch) -> None:
    from django.urls import reverse

    eid = str(dispatch.pk)
    close_open(kind="dispatch", entity_id=eid, action=ACTION_CONFIRM_GATE)
    push(
        "dispatch",
        f"Gate confirmed: {dispatch.slip_no}",
        f"{dispatch.party.name}, vehicle {dispatch.vehicle_number or '—'} — stock out",
        "high",
        link=reverse("dispatch-detail", args=[dispatch.pk]),
        entity_type="dispatch",
        entity_id=eid,
        action=ACTION_VIEW_DISPATCH,
    )
    remind_create_bill(dispatch)


def on_dispatch_billed(dispatch_id) -> None:
    if not dispatch_id:
        return
    close_open(kind="dispatch", entity_id=str(dispatch_id), action=ACTION_CREATE_BILL)


def on_dispatch_cancelled(dispatch) -> None:
    eid = str(dispatch.pk)
    close_open(kind="dispatch", entity_id=eid, action=ACTION_CONFIRM_GATE)
    close_open(kind="dispatch", entity_id=eid, action=ACTION_CREATE_BILL)
