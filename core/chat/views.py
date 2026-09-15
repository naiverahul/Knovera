"""Chat page, JSON API, AI usage report."""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from core.chat import azure, budgets, loop, permissions

log = logging.getLogger("stockflow.chat")


@login_required
def chat_page(request):
    history = loop.load_history(request)
    return render(request, "core/chat.html", {
        "history": history,
        "configured": azure.configured(),
        "question_max": int(getattr(settings, "CHAT_QUESTION_MAX_CHARS", 2000)),
    })


@require_POST
def chat_api(request):
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "error": "Sign in required."}, status=401)
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}
    question = str(payload.get("question") or "").strip()
    max_chars = int(getattr(settings, "CHAT_QUESTION_MAX_CHARS", 2000))
    if not question:
        return JsonResponse({"ok": False, "error": "Type a question."}, status=400)
    if len(question) > max_chars:
        return JsonResponse({"ok": False, "error": f"Question is longer than {max_chars} characters."}, status=400)
    if not azure.configured():
        return JsonResponse({"ok": False, "error": "AI is not configured."}, status=503)
    try:
        result = loop.answer(request, question)
    except budgets.BudgetExceeded:
        return JsonResponse({"ok": False, "error": budgets.remaining_message()}, status=429)
    except azure.AzureNotConfigured:
        return JsonResponse({"ok": False, "error": "AI is not configured."}, status=503)
    except azure.AzureError:
        log.exception("chat azure failed user=%s", request.user.pk)
        return JsonResponse({"ok": False, "error": "AI is temporarily unavailable."}, status=502)
    except Exception:
        log.exception("chat failed user=%s", request.user.pk)
        return JsonResponse({"ok": False, "error": "Could not answer that."}, status=502)
    return JsonResponse(result)


def _pct(used, limit) -> int:
    if not limit:
        return 0
    return min(100, int(round(100.0 * used / limit)))


@login_required
def report_ai(request):
    s = budgets.spent(request.user)
    own_in_pct = _pct(s["user_in"], s["user_in_limit"])
    own_out_pct = _pct(s["user_out"], s["user_out_limit"])
    show_company = permissions.can_company_ai(request.user)
    company = None
    users = []
    if show_company:
        from django.contrib.auth import get_user_model
        from django.db.models import Sum

        from core.chat_models import ChatUsage

        company = {
            "in": s["company_in"],
            "out": s["company_out"],
            "in_limit": s["company_in_limit"],
            "out_limit": s["company_out_limit"],
            "in_pct": _pct(s["company_in"], s["company_in_limit"]),
            "out_pct": _pct(s["company_out"], s["company_out_limit"]),
        }
        User = get_user_model()
        rows = (
            ChatUsage.objects.filter(usage_date=s["date"])
            .values("user_id")
            .annotate(pin=Sum("prompt_tokens"), pout=Sum("completion_tokens"))
            .order_by("-pin")
        )
        ids = [r["user_id"] for r in rows]
        names = {u.pk: u.get_username() for u in User.objects.filter(pk__in=ids)}
        for r in rows:
            users.append({
                "name": names.get(r["user_id"]) or f"user {r['user_id']}",
                "in": int(r["pin"] or 0),
                "out": int(r["pout"] or 0),
            })
    return render(request, "core/report_ai_usage.html", {
        "spent": s,
        "own_in_pct": own_in_pct,
        "own_out_pct": own_out_pct,
        "show_company": show_company,
        "company": company,
        "users": users,
    })
