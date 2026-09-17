"""Map Django request query params → report_engine filter dicts."""

from __future__ import annotations


def filters_from_request(request, *, extra: dict | None = None) -> dict:
    qp = getattr(request, "query_params", None) or request.GET
    out = {}
    for key in qp.keys():
        val = qp.get(key)
        if val is not None and val != "":
            out[key] = val
    if extra:
        out.update({k: v for k, v in extra.items() if v is not None and v != ""})
    return out
