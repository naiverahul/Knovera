"""Redis/LocMem cache for POST /rate/eval/ live previews.

Client debounce already limits traffic; this drops repeated full_eval work when
the same category + product + overrides land again (bill typing, panel reopen).
Version counters bump on rate-sheet save and rate-card edit so stale math dies.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from django.conf import settings
from django.core.cache import cache

_CAT_VER = "rate_eval:catver:{}"
_CARD_VER = "rate_eval:cardver"
_RESULT = "rate_eval:r:{}"


def _ttl() -> int:
    return int(getattr(settings, "RATE_EVAL_CACHE_TTL", 120))


def category_version(category_id: int | None) -> int:
    if not category_id:
        return 0
    key = _CAT_VER.format(category_id)
    v = cache.get(key)
    if v is None:
        cache.set(key, 0, None)
        return 0
    return int(v)


def bump_category(category_id: int | None) -> None:
    if not category_id:
        return
    key = _CAT_VER.format(category_id)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, None)


def card_version() -> int:
    v = cache.get(_CARD_VER)
    if v is None:
        cache.set(_CARD_VER, 0, None)
        return 0
    return int(v)


def bump_rate_card() -> None:
    try:
        cache.incr(_CARD_VER)
    except ValueError:
        cache.set(_CARD_VER, 1, None)


def _norm_overrides(overrides: dict | None) -> str:
    ov = overrides or {}
    flat = {str(k): "" if v is None else str(v) for k, v in ov.items()}
    return json.dumps(flat, sort_keys=True, separators=(",", ":"))


def _product_stamp(product) -> str:
    if product is None or not getattr(product, "pk", None):
        return "p0"
    rows = []
    for pv in product.rate_values.all():
        rows.append(f"{pv.variable_id}:{pv.value}")
    rows.sort()
    return "p{}:{}".format(product.pk, ",".join(rows))


def _draft_stamp(variables: list, formulas: list) -> str:
    payload = {"v": variables or [], "f": formulas or []}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def make_key(
    *,
    category_id: int | None,
    product,
    overrides: dict | None,
    definition: dict | None = None,
) -> str:
    """Stable cache key for a live-preview eval payload."""
    if isinstance(definition, dict):
        body = "draft:{}:{}:c{}".format(
            _draft_stamp(definition.get("variables") or [], definition.get("formulas") or []),
            _norm_overrides(overrides),
            card_version(),
        )
    else:
        body = "cat{}:v{}:card{}:{}:{}".format(
            category_id or 0,
            category_version(category_id),
            card_version(),
            _product_stamp(product),
            _norm_overrides(overrides),
        )
    digest = hashlib.sha256(body.encode()).hexdigest()
    return _RESULT.format(digest)


def get_result(key: str) -> dict | None:
    data = cache.get(key)
    return data if isinstance(data, dict) else None


def set_result(key: str, result: dict[str, Any]) -> None:
    cache.set(key, result, _ttl())
