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
