"""Signed endpoint for the ERP gate.

Gate scanning lives in the ERP. The ERP gate looks up and gates out challans
(dispatch slips) made here, with a request signed by the shared sign-in key.
Gate-out runs Dispatch.gate_scan: stock out once, returnable drums issued.
Nothing blocks on a missing invoice or e-way bill; the reply only says so.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .api import _dispatch_payload
from .models import Dispatch
from .qr import normalize_qr_token

SALT = "orflax-gate-api-out"
MAX_AGE = 120


def _find(code):
    code = (code or "").strip()
    if not code:
        return None
    qs = Dispatch.objects.select_related("party", "gated_by").prefetch_related("lines__product__unit")
    d = qs.filter(qr_token=normalize_qr_token(code)).first()
    if d:
        return d, Dispatch.GateConfirm.QR
    d = qs.filter(slip_no__iexact=code).first()
    return (d, Dispatch.GateConfirm.SLIP_NO) if d else None


def _warnings(d):
    out = []
    if not d.is_billed:
        out.append("No invoice yet. Accounts to bill it.")
    return out


@csrf_exempt
@require_POST
def erp_gate_api(request):
    key = getattr(settings, "SSO_KEY", "")
    if not key:
        return JsonResponse({"ok": False, "error": "Not set up."}, status=404)
    try:
        req = signing.loads(request.body.decode(), key=key, salt=SALT, max_age=MAX_AGE)
    except (signing.BadSignature, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Bad signature."}, status=403)

    found = _find(req.get("code"))
    if found is None:
        return JsonResponse({"ok": False, "error": "No such challan."}, status=404)
    d, method = found
    if req.get("op") != "out":
        return JsonResponse({**_dispatch_payload(d, confirm_method=method), "warnings": _warnings(d)})

    user = get_user_model().objects.filter(username=req.get("u") or "", is_active=True).first()
    try:
        with transaction.atomic():
            reduced = d.gate_scan(user=user, confirm_method=method)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": " ".join(exc.messages)}, status=409)
    d.refresh_from_db()
    return JsonResponse({**_dispatch_payload(d, confirm_method=d.gate_confirm_method),
                         "already_gated": not reduced, "stock_reduced": reduced, "warnings": _warnings(d)})
