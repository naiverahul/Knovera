"""Push notifications via self-hosted ntfy.

Fire-and-forget: a failed push must never block a weigh or a gate scan.
Topics: <prefix>-entry, <prefix>-dispatch, <prefix>-backup.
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


def push(kind: str, title: str, message: str, priority: str = "default") -> None:
    """kind: entry | dispatch | backup."""
    if not settings.NTFY_BASE_URL:
        return
    topic = f"{settings.NTFY_TOPIC_PREFIX}-{kind}"
    threading.Thread(target=_post, args=(topic, title, message, priority), daemon=True).start()
