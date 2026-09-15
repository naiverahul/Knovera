"""Controlled tool loop. Short answers from report JSON only."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.chat import azure, budgets, tools

log = logging.getLogger("stockflow.chat")

SESSION_KEY = "chat_thread"
MAX_HISTORY = 6

SYSTEM = (
    "You are Stockflow's read-only report assistant for this one company. "
    "Answer only from tool JSON. Never invent numbers, counts, or party names. "
    "If a name is not in the tool JSON, do not write it. "
    "Do not add a top-supplier or top-customer table unless top_parties is in the tool result. "
    "Do not invent pending-bill counts or overdue. ar_ap_totals is totals only. "
    "If find_party returns several matches, list them and ask which one. Do not guess. "
    "If a tool returns ok false or nothing found, say so. "
    "Refuse questions unrelated to this company's books, stock, sales, purchases, "
    "receivables, payables, expenses, or dashboard (homework, trivia, general chat). "
    "Keep the refuse short. "
    "Format money as Indian rupees like ₹2,45,000. "
    "Pass periods such as this month, last month, this fy, or ISO dates to tools. "
    "Do not invent a financial-year start. "
    "Do not request organization ids. "
    "Short business answers only."
)

NO_TOOLS = (
    "I only answer from this company's Stockflow reports. "
    "Ask about a party, stock, sales, purchases, payables, or today's dashboard."
)

TOOL_LABELS = {
    "find_party": "party search",
    "party_ledger_summary": "party ledger",
    "stock_snapshot": "stock",
    "sales_summary": "sales book",
    "purchase_summary": "purchase book",
    "ar_ap_totals": "receivables / payables",
    "dashboard_kpis": "dashboard",
}


def load_history(request) -> list:
    raw = request.session.get(SESSION_KEY)
    if not raw or not isinstance(raw, dict):
        return []
    ts = parse_datetime(str(raw.get("ts") or ""))
    if ts is None:
        return []
    if timezone.is_naive(ts):
        ts = timezone.make_aware(ts, timezone.get_current_timezone())
    age = timezone.now() - ts
    if age > timedelta(seconds=int(getattr(settings, "CHAT_HISTORY_SECONDS", 3600))):
        request.session.pop(SESSION_KEY, None)
        return []
    msgs = raw.get("messages") or []
    out = []
    for m in msgs:
        role = m.get("role")
        content = m.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content.strip()})
    return out[-MAX_HISTORY:]


def save_history(request, history: list) -> None:
    request.session[SESSION_KEY] = {
        "ts": timezone.now().isoformat(),
        "messages": history[-MAX_HISTORY:],
    }
    request.session.modified = True


def _tool_args(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def answer(request, question: str) -> dict:
    user = request.user
    request_id = uuid.uuid4()
    history = load_history(request)
    messages = [{"role": "system", "content": SYSTEM}]
    messages.extend(history)
    messages.append({"role": "user", "content": question})
    used_tools: list[str] = []
    model_calls = 0
    tool_calls = 0
    max_model = int(getattr(settings, "CHAT_MAX_MODEL_CALLS", 4))
    max_tools = int(getattr(settings, "CHAT_MAX_TOOL_CALLS", 6))
    prompt_total = 0
    completion_total = 0
    t0 = time.monotonic()

    while model_calls < max_model:
        budgets.ensure_allowed(user)
        model_calls += 1
        resp = azure.complete(messages, tools.OPENAI_TOOLS)
        pin, pout = azure.usage_of(resp)
        prompt_total += pin
        completion_total += pout
        budgets.record(
            user, pin, pout, request_id, ok=True, tools=used_tools[-6:],
        )
        choice = (resp.choices or [None])[0]
        msg = getattr(choice, "message", None) if choice is not None else None
        if msg is None:
            break
        calls = getattr(msg, "tool_calls", None) or []
        if calls:
            messages.append({
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.function.name,
                            "arguments": c.function.arguments or "{}",
                        },
                    }
                    for c in calls
                ],
            })
            for call in calls:
                if tool_calls >= max_tools:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps({"ok": False, "error": "Tool limit for this question."}),
                    })
                    continue
                name = (call.function.name or "").strip()
                args = _tool_args(call.function.arguments)
                tool_calls += 1
                used_tools.append(name)
                t_tool = time.monotonic()
                result = tools.execute(user, name, args)
                log.info(
                    "chat tool request=%s user=%s tool=%s ms=%s",
                    request_id, user.pk, name, int((time.monotonic() - t_tool) * 1000),
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, default=str),
                })
            continue
        text = (msg.content or "").strip()
        if not used_tools:
            text = NO_TOOLS
        elif not text:
            text = "I could not form an answer from the available reports."
        visible = history + [
            {"role": "user", "content": question},
            {"role": "assistant", "content": text},
        ]
        save_history(request, visible)
        log.info(
            "chat request=%s user=%s ms=%s tokens=%s/%s tools=%s",
            request_id, user.pk, int((time.monotonic() - t0) * 1000),
            prompt_total, completion_total, ",".join(used_tools) or "-",
        )
        return {
            "ok": True,
            "answer": text,
            "tools": used_tools,
            "sources": [TOOL_LABELS.get(t, t) for t in used_tools],
            "usage": {"prompt_tokens": prompt_total, "completion_tokens": completion_total},
            "request_id": str(request_id),
        }

    fallback = "I could not finish that question. Try a narrower period or party name."
    save_history(request, history + [
        {"role": "user", "content": question},
        {"role": "assistant", "content": fallback},
    ])
    return {
        "ok": True,
        "answer": fallback,
        "tools": used_tools,
        "sources": [TOOL_LABELS.get(t, t) for t in used_tools],
        "usage": {"prompt_tokens": prompt_total, "completion_tokens": completion_total},
        "request_id": str(request_id),
    }
