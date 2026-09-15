"""Fail-closed daily token caps. Postgres is law; Redis is a fast hint."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import Sum
from django.utils import timezone

from core.chat_models import ChatUsage


class BudgetExceeded(Exception):
    def __init__(self, scope: str = "user"):
        self.scope = scope
        super().__init__(scope)


def usage_date():
    return timezone.localdate()


def _ttl_seconds() -> int:
    now = timezone.localtime()
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60, int((nxt - now).total_seconds()))


def _cache_keys(user_id, day):
    ds = day.isoformat()
    return (
        f"chat:u:{user_id}:{ds}:in",
        f"chat:u:{user_id}:{ds}:out",
        f"chat:c:{ds}:in",
        f"chat:c:{ds}:out",
    )


def _db_sums(day, user=None):
    qs = ChatUsage.objects.filter(usage_date=day)
    if user is not None:
        qs = qs.filter(user=user)
    row = qs.aggregate(pin=Sum("prompt_tokens"), pout=Sum("completion_tokens"))
    return int(row["pin"] or 0), int(row["pout"] or 0)


def spent(user) -> dict:
    day = usage_date()
    db_u_in, db_u_out = _db_sums(day, user)
    db_c_in, db_c_out = _db_sums(day)
    return {
        "date": day,
        "user_in": db_u_in,
        "user_out": db_u_out,
        "company_in": db_c_in,
        "company_out": db_c_out,
        "user_in_limit": int(settings.CHAT_USER_INPUT_DAILY),
        "user_out_limit": int(settings.CHAT_USER_OUTPUT_DAILY),
        "company_in_limit": int(settings.CHAT_COMPANY_INPUT_DAILY),
        "company_out_limit": int(settings.CHAT_COMPANY_OUTPUT_DAILY),
    }


def ensure_allowed(user) -> None:
    s = spent(user)
    if s["user_in"] >= s["user_in_limit"] or s["user_out"] >= s["user_out_limit"]:
        raise BudgetExceeded("user")
    if s["company_in"] >= s["company_in_limit"] or s["company_out"] >= s["company_out_limit"]:
        raise BudgetExceeded("company")


def _bump(key, amount: int) -> None:
    if amount <= 0:
        return
    ttl = _ttl_seconds()
    try:
        try:
            cache.incr(key, amount)
            return
        except ValueError:
            cache.add(key, 0, ttl)
            cache.incr(key, amount)
    except Exception:
        return


def record(user, prompt_tokens: int, completion_tokens: int, request_id, *, ok=True, error_code="", tools=None):
    day = usage_date()
    pin = max(0, int(prompt_tokens or 0))
    pout = max(0, int(completion_tokens or 0))
    ChatUsage.objects.create(
        user=user,
        usage_date=day,
        prompt_tokens=pin,
        completion_tokens=pout,
        request_id=request_id,
        deployment=getattr(settings, "AZURE_OPENAI_DEPLOYMENT", "") or "",
        ok=ok,
        error_code=error_code or "",
        tools=list(tools or []),
    )
    uk_in, uk_out, ck_in, ck_out = _cache_keys(user.pk, day)
    _bump(uk_in, pin)
    _bump(uk_out, pout)
    _bump(ck_in, pin)
    _bump(ck_out, pout)


def remaining_message() -> str:
    return "Your daily AI usage limit has been reached. Please try again after midnight IST."
