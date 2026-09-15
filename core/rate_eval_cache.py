"""Redis/LocMem cache for POST /rate/eval/ live previews.

Client debounce already limits traffic; this drops repeated full_eval work when
the same category + product + overrides land again (bill typing, panel reopen).
Version counters bump on rate-sheet save, rate-card edit, and product rate-value
writes so stale math dies.

Keys use product id + product version — not a DB stamp — so a cache HIT does
not touch Postgres.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from django.conf import settings
from django.core.cache import cache

_CAT_VER = "rate_eval:catver:{}"
_CARD_VER = "rate_eval:cardver"
_PROD_VER = "rate_eval:prodver:{}"
_PROD_CAT = "rate_eval:prodcat:{}"
_RESULT = "rate_eval:r:{}"


def _ttl() -> int:
    return int(getattr(settings, "RATE_EVAL_CACHE_TTL", 120))


def _ver(key: str) -> int:
    v = cache.get(key)
    if v is None:
        cache.set(key, 0, None)
        return 0
    return int(v)


def _incr(key: str) -> None:
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, None)


def parse_id(raw) -> int | None:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def category_version(category_id: int | None) -> int:
    if not category_id:
        return 0
    return _ver(_CAT_VER.format(category_id))


def bump_category(category_id: int | None) -> None:
    if not category_id:
        return
    _incr(_CAT_VER.format(category_id))


def card_version() -> int:
    return _ver(_CARD_VER)


def bump_rate_card() -> None:
    _incr(_CARD_VER)


def product_version(product_id: int | None) -> int:
    if not product_id:
        return 0
    return _ver(_PROD_VER.format(product_id))


def bump_product(product_id: int | None) -> None:
    if not product_id:
        return
    cache.delete(_PROD_CAT.format(product_id))
    _incr(_PROD_VER.format(product_id))


def remember_product_category(product_id: int | None, category_id: int | None) -> None:
    if not product_id:
        return
    cache.set(_PROD_CAT.format(product_id), int(category_id or 0), None)


def cached_category_for_product(product_id: int | None) -> int | None:
    if not product_id:
        return None
    v = cache.get(_PROD_CAT.format(product_id))
    if v is None:
        return None
    v = int(v)
    return v if v > 0 else None


def _norm_overrides(overrides: dict | None) -> str:
    ov = overrides or {}
    flat = {str(k): "" if v is None else str(v) for k, v in ov.items()}
    return json.dumps(flat, sort_keys=True, separators=(",", ":"))


def _draft_stamp(variables: list, formulas: list) -> str:
    payload = {"v": variables or [], "f": formulas or []}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def make_key(
    *,
    category_id: int | None,
    overrides: dict | None,
    product=None,
    product_id: int | None = None,
    definition: dict | None = None,
) -> str:
    """Stable cache key for a live-preview eval payload. No ORM reads."""
    pid = product_id if product_id is not None else getattr(product, "pk", None)
    if isinstance(definition, dict):
        body = "draft:{}:{}:c{}".format(
            _draft_stamp(definition.get("variables") or [], definition.get("formulas") or []),
            _norm_overrides(overrides),
            card_version(),
        )
    else:
        body = "cat{}:v{}:card{}:p{}:pv{}:{}".format(
            category_id or 0,
            category_version(category_id),
            card_version(),
            pid or 0,
            product_version(pid),
            _norm_overrides(overrides),
        )
    digest = hashlib.sha256(body.encode()).hexdigest()
    return _RESULT.format(digest)


def get_result(key: str) -> dict | None:
    data = cache.get(key)
    return data if isinstance(data, dict) else None


def set_result(key: str, result: dict[str, Any]) -> None:
    cache.set(key, result, _ttl())
