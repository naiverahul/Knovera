"""REST endpoints for the scale agent, the gate mobile app, and backup.sh."""

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime

from .models import BackupRun, Bill, Booking, Dispatch, EntryBatch, EntryMode, GateScanEvent, Party, Product, WeighLine
from . import costing, hot_cache
from .tutorial import write_blocked
from .gate_cache import build_snapshot
from .qr import normalize_qr_token


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def scale_print(request):
    """Scale agent posts here on every PRINT.

    Body: {"station": "weigh1", "weight_kg": "42.500", "units": 10 (optional)}
    Rejected when no batch is open on that station or weight > machine limit.
    """
    station = request.data.get("station", "")
    batch = EntryBatch.objects.filter(station=station, status=EntryBatch.Status.OPEN).first()
    if batch is None:
        return Response(
            {"saved": False, "error": "No open batch on this station."},
            status=status.HTTP_409_CONFLICT,
        )
    try:
        weight = Decimal(str(request.data.get("weight_kg")))
    except (InvalidOperation, TypeError):
        return Response({"saved": False, "error": "Bad weight."}, status=status.HTTP_400_BAD_REQUEST)

    units = int(request.data.get("units") or batch.default_units_per_print)
    is_remainder = bool(request.data.get("is_remainder", False))
    try:
        line = WeighLine(
            batch=batch,
            units=units,
            weight_kg=weight,
            entry_mode=EntryMode.MACHINE,
            is_remainder=is_remainder,
            created_by=request.user,
        )
        line.save()
    except ValidationError as exc:
        return Response({"saved": False, "error": exc.messages}, status=status.HTTP_400_BAD_REQUEST)

    return Response(
        {
            "saved": True,
            "line_id": line.pk,
            "batch_total_units": batch.total_units,
            "batch_total_kg": str(batch.total_kg),
        }
    )


def _resolve_dispatch(request):
    """Find dispatch by QR token (preferred) or typed slip_no. Returns (dispatch, method) or (None, "")."""
    token = (request.data.get("qr_token") or request.query_params.get("qr_token") or "").strip()
    slip_no = (request.data.get("slip_no") or request.query_params.get("slip_no") or "").strip().upper()

    if token:
        token = normalize_qr_token(token)
        dispatch = Dispatch.objects.filter(qr_token=token).select_related(
            "party", "gated_by"
        ).prefetch_related(
            "lines__product__unit"
        ).first()
        if dispatch:
            return dispatch, Dispatch.GateConfirm.QR

    candidate = slip_no or token
    if candidate:
        dispatch = Dispatch.objects.filter(slip_no__iexact=candidate).select_related(
            "party", "gated_by"
        ).prefetch_related(
            "lines__product__unit"
        ).first()
        if dispatch:
            return dispatch, Dispatch.GateConfirm.SLIP_NO

    return None, ""


def _stock_impact_rows(dispatch: Dispatch) -> list[dict]:
    """Preview finished-goods on-hand before/after this slip. Does not write stock."""
    rows = []
    gated = dispatch.gated_at is not None
    for line in dispatch.lines.all():
        product = line.product
        unit = line.product.unit.code if line.product.unit_id else "NOS"
        qty = line.units
        on_hand = product.on_hand
        if gated:
            after = on_hand
            before = on_hand + qty
        else:
            before = on_hand
            after = on_hand - qty
        rows.append({
            "product": product.name,
            "code": product.code,
            "product_id": product.pk,
            "unit": unit,
            "before": str(before),
            "dispatch": str(qty),
            "after": str(after),
        })
    return rows


def _dispatch_payload(dispatch: Dispatch, *, confirm_method: str = "") -> dict:
    lines = [
        {
            "product": line.product.name,
            "code": line.product.code,
            "product_id": line.product_id,
            "unit": line.product.unit.code if line.product.unit_id else "NOS",
            "units": str(line.units),
            "weight_kg": str(line.weight_kg) if line.weight_kg is not None else "",
        }
        for line in dispatch.lines.all()
    ]
    gated_by = ""
    if dispatch.gated_by_id:
        gated_by = dispatch.gated_by.get_full_name() or dispatch.gated_by.get_username()
    return {
        "ok": True,
        "id": dispatch.pk,
        "slip_no": dispatch.slip_no,
        "party": dispatch.party.name,
        "party_id": dispatch.party_id,
        "transport": dispatch.transport_name,
        "vehicle": dispatch.vehicle_number,
        "dispatch_date": dispatch.created_at.date().isoformat() if dispatch.created_at else "",
        "status": dispatch.status,
        "status_display": dispatch.get_status_display(),
        "publish": dispatch.publish_label,
        "billing": dispatch.billing_label,
        "is_billed": dispatch.is_billed,
        "bill_no": dispatch.billing_bill.bill_no if dispatch.billing_bill else "",
        "bill_id": dispatch.billing_bill.pk if dispatch.billing_bill else None,
        "gated": dispatch.gated_at is not None,
        "gated_at": dispatch.gated_at.isoformat() if dispatch.gated_at else None,
        "gated_by": gated_by,
        "can_dispatch": (
            dispatch.gated_at is None and dispatch.status == Dispatch.Status.PUBLISHED
        ),
        "lines": lines,
        "stock_impact": _stock_impact_rows(dispatch),
        "confirm_method": confirm_method or dispatch.gate_confirm_method,
        "confirm_method_display": (
            dict(Dispatch.GateConfirm.choices).get(confirm_method or dispatch.gate_confirm_method, "")
        ),
    }


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def gate_lookup(request):
    """Fetch slip details from QR (or typed slip no) — does NOT reduce stock yet."""
    dispatch, method = _resolve_dispatch(request)
    if dispatch is None:
        return Response(
            {"ok": False, "error": "Unknown slip — scan the QR on the printout."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return Response(_dispatch_payload(dispatch, confirm_method=method))


def _idempotency_key(request) -> str:
    return (request.headers.get("Idempotency-Key") or "").strip()[:128]


def _parse_scanned_at(raw):
    if not raw:
        return timezone.now()
    parsed = parse_datetime(str(raw).strip())
    if parsed is None:
        return timezone.now()
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _event_payload(event: GateScanEvent) -> dict:
    dispatch = event.dispatch
    payload = _dispatch_payload(dispatch, confirm_method=dispatch.gate_confirm_method)
    reduced = event.result == GateScanEvent.Result.STOCK_REDUCED
    payload["already_gated"] = not reduced
    payload["stock_reduced"] = reduced
    payload["replayed"] = True
    return payload


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def gate_scan(request):
    """Mark material dispatched: reduce stock once for the scanned slip.

    Body: {"qr_token": "<uuid>"} preferred; {"slip_no": "DS…"} as fallback.
    Call gate_lookup first to preview, then this to confirm.
    Optional Idempotency-Key header: replay is a no-op stock write.
    """
    key = _idempotency_key(request)
    if key:
        existing = (
            GateScanEvent.objects.select_related("dispatch", "dispatch__party", "dispatch__gated_by")
            .prefetch_related("dispatch__lines__product__unit")
            .filter(idempotency_key=key)
            .first()
        )
        if existing:
            return Response(_event_payload(existing))

    dispatch, confirm_method = _resolve_dispatch(request)
    if dispatch is None:
        if write_blocked(request):
            return Response({"ok": False, "error": "Practice mode — nothing is saved."},
                            status=status.HTTP_409_CONFLICT)
        return Response(
            {"ok": False, "error": "Unknown slip — scan the QR on the printout."},
            status=status.HTTP_404_NOT_FOUND,
        )

    try:
        reduced = dispatch.gate_scan(user=request.user, confirm_method=confirm_method)
    except ValidationError as exc:
        return Response({"ok": False, "error": exc.messages}, status=status.HTTP_409_CONFLICT)

    dispatch.refresh_from_db()
    if key:
        result = (
            GateScanEvent.Result.STOCK_REDUCED if reduced else GateScanEvent.Result.ALREADY_GATED
        )
        try:
            with transaction.atomic():
                GateScanEvent.objects.create(
                    idempotency_key=key,
                    dispatch=dispatch,
                    user=request.user,
                    device_label=(request.data.get("device_label") or "")[:80],
                    scanned_at=_parse_scanned_at(request.data.get("scanned_at")),
                    result=result,
                    decoder=(request.data.get("decoder") or "")[:40],
                )
        except IntegrityError:
            existing = (
                GateScanEvent.objects.select_related("dispatch", "dispatch__party", "dispatch__gated_by")
                .prefetch_related("dispatch__lines__product__unit")
                .get(idempotency_key=key)
            )
            return Response(_event_payload(existing))

    payload = _dispatch_payload(dispatch, confirm_method=dispatch.gate_confirm_method)
    payload["already_gated"] = not reduced
    payload["stock_reduced"] = reduced
    payload["replayed"] = False
    return Response(payload)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def gate_health(request):
    return Response({"ok": True})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def gate_pending_cache(request):
    """Ed25519-signed pending slips for offline gate confirm."""
    qs = Dispatch.pending_gate().select_related("party").order_by("pk")
    return Response(build_snapshot(qs))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def dispatch_to_bill(request, dispatch_id: int):
    try:
        dispatch = Dispatch.objects.get(pk=dispatch_id)
    except Dispatch.DoesNotExist:
        return Response({"ok": False, "error": "No such dispatch."}, status=status.HTTP_404_NOT_FOUND)
    bill = Bill.from_dispatch(dispatch, user=request.user)
    return Response({"ok": True, "bill_no": bill.bill_no, "grand_total": str(bill.grand_total)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def backup_report(request):
    """backup.sh reports every run here; signals push the ntfy notification."""
    run = BackupRun.objects.create(
        started_at=request.data.get("started_at") or timezone.now(),
        finished_at=timezone.now(),
        result=request.data.get("result", BackupRun.Result.FAILURE),
        dump_size_bytes=request.data.get("dump_size_bytes"),
        sha256=request.data.get("sha256", ""),
        pendrive_verified=bool(request.data.get("pendrive_verified", False)),
        restore_test_passed=bool(request.data.get("restore_test_passed", False)),
        s3_uploaded=bool(request.data.get("s3_uploaded", False)),
        detail=request.data.get("detail", ""),
    )
    return Response({"ok": True, "id": run.pk})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def product_search(request):
    """Product picker search.

    Query params (all optional): ``q`` name/code/HSN text, ``stage`` comma list
    (``raw,bare``), ``can_sell=1`` / ``can_buy=1`` / ``can_make=1``,
    ``active=0`` to include inactive, ``limit`` (default 50, max 200).
    """
    from django.db.models import Q

    params = request.query_params
    qs = Product.objects.select_related("unit")
    if params.get("active") != "0":
        qs = qs.filter(is_active=True)
    qs = qs.from_params(params)
    q = (params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(hsn_code__icontains=q))
    try:
        limit = max(1, min(int(params.get("limit") or 50), 200))
    except ValueError:
        limit = 50
    rows = [
        {
            "id": p.pk, "code": p.code, "name": p.name, "stage": p.stage,
            "unit": p.unit.code if p.unit_id else "",
            "hsn": p.hsn_code or "",
            "can_buy": p.can_buy, "can_make": p.can_make, "can_sell": p.can_sell,
        }
        for p in qs.order_by("name")[:limit]
    ]
    return Response({"ok": True, "products": rows})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def raw_material_price_history(request, product_code: str):
    """Price timeline + weighted average for one product code."""
    product = Product.objects.filter(code__iexact=product_code.strip()).first()
    if product is None:
        return Response({"ok": False, "error": "No such product."}, status=status.HTTP_404_NOT_FOUND)
    as_of = request.query_params.get("as_of")
    date_from = request.query_params.get("from")
    try:
        as_of_d = timezone.datetime.strptime(as_of, "%Y-%m-%d").date() if as_of else None
        from_d = timezone.datetime.strptime(date_from, "%Y-%m-%d").date() if date_from else None
    except ValueError:
        return Response({"ok": False, "error": "Dates must be YYYY-MM-DD."}, status=status.HTTP_400_BAD_REQUEST)
    qs = product.price_history.all()
    if as_of_d:
        qs = qs.filter(effective_from__lte=as_of_d)
    if from_d:
        qs = qs.filter(effective_from__gte=from_d)
    history = [
        {
            "effective_from": r.effective_from.isoformat(),
            "qty": str(r.qty),
            "rate": str(r.rate),
            "source": r.source,
            "note": r.note,
            "purchase_no": (
                r.purchase_line.purchase.purchase_no
                if r.purchase_line_id and r.purchase_line.purchase_id else ""
            ),
        }
        for r in qs.select_related("purchase_line__purchase")[:500]
    ]
    return Response({
        "ok": True,
        "product_code": product.code,
        "product_name": product.name,
        "average_cost": str(costing.average_raw_cost(product, as_of=as_of_d, date_from=from_d)),
        "bom_unit_cost": str(costing.bom_unit_cost(product, as_of=as_of_d)),
        "unit_cost": str(costing.unit_cost(product, as_of=as_of_d)),
        "history": history,
    })


def _dec(value) -> str:
    if value is None:
        return ""
    return str(value)


def _booking_payload(booking: Booking) -> dict:
    proc = booking.processing
    return {
        "ok": True,
        "id": booking.pk,
        "booking_no": booking.booking_no,
        "status": booking.status,
        "party_id": booking.party_id,
        "party": booking.party.name,
        "booking_date": booking.booking_date.isoformat(),
        "required_date": booking.required_date.isoformat() if booking.required_date else "",
        "notes": booking.notes,
        "dispatch_id": booking.dispatch_id,
        "kind": booking.kind,
        "mode": booking.mode,
        "print_total": _dec(booking.print_total),
        "processing": None if proc is None else {
            "description": proc.description,
            "qty": _dec(proc.qty),
            "rate": _dec(proc.rate),
            "cost": _dec(proc.cost),
        },
        "materials": [
            {
                "id": row.pk,
                "product_id": row.product_id,
                "qty": _dec(row.qty),
                "rate": _dec(row.rate),
            }
            for row in booking.materials.all()
        ],
        "lines": [
            {
                "id": ln.pk,
                "product_id": ln.product_id,
                "code": ln.product.code,
                "name": ln.product.name,
                "unit": ln.product.unit.code if ln.product_id and ln.product.unit_id else "NOS",
                "qty": _dec(ln.qty),
                "drawn": _dec(ln.drawn_qty()),
                "remaining": _dec(ln.remaining_qty()),
                "booked_rate": _dec(ln.booked_rate),
                "default_rate": _dec(ln.default_rate),
                "unit_cost": _dec(ln.unit_cost),
                "on_hand": _dec(ln.on_hand),
                "available": _dec(ln.available),
                "category_id": ln.category_id,
                "category_name": ln.category_name,
                "goods_type": ln.goods_type,
                "rate_calc": ln.rate_calc,
            }
            for ln in booking.lines.select_related("product", "product__unit").prefetch_related(
                "bill_draws", "purchase_draws",
            )
        ],
    }


def _parse_date(raw):
    from datetime import date as date_cls

    if not raw:
        return None
    if isinstance(raw, date_cls):
        return raw
    try:
        return date_cls.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _booking_write_fields(request):
    """Parse create/update body. Returns (error Response or None, kwargs)."""
    try:
        party_id = int(request.data.get("party_id") or 0)
    except (TypeError, ValueError):
        party_id = 0
    party = Party.objects.filter(pk=party_id, is_active=True).first()
    if party is None:
        return Response(
            {"ok": False, "error": "Customer / supplier required."},
            status=status.HTTP_400_BAD_REQUEST,
        ), None
    lines = request.data.get("lines") or []
    if isinstance(lines, str):
        try:
            import json as _json
            lines = _json.loads(lines)
        except ValueError:
            return Response(
                {"ok": False, "error": "lines must be a list."},
                status=status.HTTP_400_BAD_REQUEST,
            ), None
    if not isinstance(lines, list):
        return Response(
            {"ok": False, "error": "lines must be a list."},
            status=status.HTTP_400_BAD_REQUEST,
        ), None
    notes = (request.data.get("notes") or "")[:200]
    kind = str(request.data.get("kind") or Booking.Kind.SALE).strip().lower()
    mode = request.data.get("mode")
    mode = str(mode).strip().lower() if mode else None
    raw_status = str(request.data.get("status") or Booking.Status.CONFIRMED).strip().lower()
    if raw_status not in (Booking.Status.DRAFT, Booking.Status.CONFIRMED):
        raw_status = Booking.Status.CONFIRMED
    processing = request.data.get("processing")
    if not isinstance(processing, dict):
        processing = None
    materials = request.data.get("materials") or []
    if not isinstance(materials, list):
        materials = []
    return None, {
        "party": party,
        "lines": lines,
        "notes": notes,
        "kind": kind,
        "mode": mode,
        "status": raw_status,
        "required_date": _parse_date(request.data.get("required_date")),
        "booking_date": _parse_date(request.data.get("booking_date")),
        "processing": processing,
        "materials": materials,
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def booking_default_rate(request):
    """Quote: stock position, rate sheet, default commercial rate."""
    from . import booking_position

    pid = request.query_params.get("product_id") or request.query_params.get("product")
    code = (request.query_params.get("product_code") or "").strip()
    product = None
    if pid:
        product = (
            Product.objects.filter(pk=pid, is_active=True)
            .select_related("unit", "category")
            .prefetch_related("category__variables", "category__formulas", "bom_lines__raw_material__unit")
            .first()
        )
    elif code:
        product = (
            Product.objects.filter(code__iexact=code, is_active=True)
            .select_related("unit", "category")
            .prefetch_related("category__variables", "category__formulas", "bom_lines__raw_material__unit")
            .first()
        )
    if product is None:
        return Response({"ok": False, "error": "No such product."}, status=status.HTTP_404_NOT_FOUND)
    qty = request.query_params.get("qty") or None
    required_date = _parse_date(request.query_params.get("required_date"))
    q = costing.booking_quote(product, qty=qty, required_date=required_date)
    body = booking_position.jsonable(q)
    body["ok"] = True
    if q.get("rate_engine") is not None:
        body["rate_engine"] = _dec(q["rate_engine"])
    body["default_rate"] = _dec(q["default_rate"])
    return Response(body)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def booking_material_balances(request):
    """Pooled RM balance for booking/bill (sale) or purchase-order (purchase) screens."""
    try:
        party_id = int(request.query_params.get("party_id") or 0)
    except (TypeError, ValueError):
        party_id = 0
    if party_id <= 0:
        return Response(
            {"ok": False, "error": "party_id required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    kind = (request.query_params.get("kind") or "sale").strip().lower()
    if kind not in {Booking.Kind.SALE, Booking.Kind.PURCHASE}:
        kind = Booking.Kind.SALE
    product_ids = {
        int(value) for value in request.query_params.getlist("product_id")
        if str(value).isdigit()
    }
    exclude_bill = request.query_params.get("exclude_bill") or ""
    exclude_booking = request.query_params.get("exclude_booking") or ""
    exclude_purchase = request.query_params.get("exclude_purchase") or ""
    exclude_bill_id = int(exclude_bill) if exclude_bill.isdigit() else None
    exclude_booking_id = int(exclude_booking) if exclude_booking.isdigit() else None
    exclude_purchase_id = int(exclude_purchase) if exclude_purchase.isdigit() else None

    def _build():
        if kind == Booking.Kind.PURCHASE:
            balances = Booking.supplier_material_balances(
                party_id,
                product_ids or None,
                exclude_booking_id=exclude_booking_id,
                exclude_purchase_id=exclude_purchase_id,
            )
        else:
            balances = Booking.customer_material_balances(
                party_id,
                product_ids or None,
                exclude_bill_id=exclude_bill_id,
                exclude_booking_id=exclude_booking_id,
            )
        if product_ids:
            products = Product.objects.filter(pk__in=product_ids).select_related("unit")
            for product in products:
                row = balances[product.pk]
                row["name"] = product.name
                row["code"] = product.code
                row["unit"] = product.unit.code if product.unit_id else ""
        return {
            "ok": True,
            "kind": kind,
            "materials": [
                {
                    **row,
                    "remaining": _dec(row["remaining"]),
                    "average_rate": _dec(row["average_rate"]),
                    "last_rate": _dec(row["last_rate"]),
                    "fifo_rate": _dec(row.get("fifo_rate") or 0),
                    "fifo_qty": _dec(row.get("fifo_qty") or 0),
                }
                for row in balances.values()
            ],
        }

    return Response(hot_cache.get_material_balances(
        party_id, product_ids, exclude_bill_id, exclude_booking_id, _build, kind=kind,
    ))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def booking_create(request):
    """Create a draft or confirmed booking. Over-commit is allowed; position is on the detail page."""
    blocked = write_blocked(request)
    if blocked:
        return blocked
    err, fields = _booking_write_fields(request)
    if err is not None:
        return err
    try:
        booking = Booking.create_reserved(
            party=fields["party"], lines=fields["lines"], user=request.user,
            notes=fields["notes"], kind=fields["kind"], mode=fields["mode"],
            status=fields["status"], required_date=fields["required_date"],
            booking_date=fields["booking_date"], materials=fields["materials"],
            processing=fields["processing"],
        )
    except ValidationError as exc:
        return Response(
            {"ok": False, "error": "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )
    booking = (
        Booking.objects.select_related("party")
        .prefetch_related("lines__product", "processings")
        .get(pk=booking.pk)
    )
    return Response(_booking_payload(booking), status=status.HTTP_201_CREATED)


@api_view(["GET", "POST", "PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def booking_reserve(request, pk: int):
    """GET retrieve. POST confirm draft. PUT update. DELETE when unblocked."""
    blocked = write_blocked(request)
    if blocked:
        return blocked
    booking = (
        Booking.objects.filter(pk=pk).select_related("party", "dispatch")
        .prefetch_related(
            "lines__product", "lines__bill_draws", "lines__purchase_draws",
            "materials__product", "processings",
        )
        .first()
    )
    if booking is None:
        return Response({"ok": False, "error": "No such booking."}, status=status.HTTP_404_NOT_FOUND)
    if request.method == "GET":
        return Response(_booking_payload(booking))
    if request.method == "DELETE":
        blockers = booking.delete_blockers()
        if blockers:
            return Response(
                {"ok": False, "error": " ".join(blockers)},
                status=status.HTTP_409_CONFLICT,
            )
        booking.delete()
        return Response({"ok": True})
    if request.method == "PUT":
        err, fields = _booking_write_fields(request)
        if err is not None:
            return err
        try:
            booking.update_reserved(
                party=fields["party"], lines=fields["lines"], notes=fields["notes"],
                booking_date=fields["booking_date"], required_date=fields["required_date"],
                materials=fields["materials"], processing=fields["processing"],
            )
        except ValidationError as exc:
            return Response(
                {"ok": False, "error": "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        booking = (
            Booking.objects.select_related("party")
            .prefetch_related("lines__product", "processings")
            .get(pk=booking.pk)
        )
        return Response(_booking_payload(booking))
    if booking.status in Booking.COMMITTED_STATUSES:
        return Response(_booking_payload(booking))
    try:
        booking.confirm()
    except ValidationError as exc:
        return Response(
            {"ok": False, "error": "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)},
            status=status.HTTP_409_CONFLICT,
        )
    booking.refresh_from_db()
    return Response(_booking_payload(booking))


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def booking_standing(request):
    """Reserved bookings for a party with remaining qty (bill/purchase picker)."""
    try:
        party_id = int(request.query_params.get("party_id") or 0)
    except (TypeError, ValueError):
        party_id = 0
    if party_id <= 0:
        return Response({"ok": False, "error": "party_id required."}, status=status.HTTP_400_BAD_REQUEST)
    kind = str(request.query_params.get("kind") or Booking.Kind.SALE).strip().lower()
    if kind not in Booking.Kind.values:
        return Response({"ok": False, "error": "kind must be sale or purchase."}, status=status.HTTP_400_BAD_REQUEST)
    exclude_bill = request.query_params.get("exclude_bill") or ""
    exclude_purchase = request.query_params.get("exclude_purchase") or ""
    exclude_bill_id = int(exclude_bill) if exclude_bill.isdigit() else None
    exclude_purchase_id = int(exclude_purchase) if exclude_purchase.isdigit() else None

    def _build():
        rows = Booking.standing_for(
            party_id, kind,
            exclude_bill_id=exclude_bill_id,
            exclude_purchase_id=exclude_purchase_id,
        )
        bookings = []
        for row in rows:
            bookings.append({
                "id": row["id"],
                "booking_no": row["booking_no"],
                "booking_date": row["booking_date"].isoformat(),
                "notes": row["notes"],
                "lines": [
                    {
                        "id": ln["id"],
                        "source": ln.get("source") or "line",
                        "product_id": ln["product_id"],
                        "code": ln["code"],
                        "name": ln["name"],
                        "qty": _dec(ln["qty"]),
                        "drawn": _dec(ln["drawn"]),
                        "remaining": _dec(ln["remaining"]),
                        "booked_rate": _dec(ln["booked_rate"]),
                    }
                    for ln in row["lines"]
                ],
            })
        targets = [
            {
                "id": t["id"],
                "booking_no": t["booking_no"],
                "product_id": t["product_id"],
                "code": t["code"],
                "qty": _dec(t["qty"]),
                "remaining": _dec(t["remaining"]),
                "booked_rate": _dec(t["booked_rate"]),
                "newest": t["newest"],
            }
            for t in Booking.extend_targets(
                party_id, kind,
                exclude_bill_id=exclude_bill_id,
                exclude_purchase_id=exclude_purchase_id,
            )
        ]
        return {"ok": True, "bookings": bookings, "targets": targets}

    return Response(hot_cache.get_standing(
        party_id, kind, exclude_bill_id, exclude_purchase_id, _build,
    ))


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def booking_options(request):
    """Bookings one voucher line may draw (Booking column on sale / purchase vouchers).

    ``party_id`` + ``product_id`` + ``kind`` (sale|purchase). Oldest first; see
    ``core.booking_options`` for which stage lists which bookings.
    """
    from . import booking_options as rules

    def _int(name):
        raw = request.query_params.get(name) or ""
        return int(raw) if raw.isdigit() else 0

    party_id, product_id = _int("party_id"), _int("product_id")
    if party_id <= 0 or product_id <= 0:
        return Response(
            {"ok": False, "error": "party_id and product_id required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    kind = str(request.query_params.get("kind") or Booking.Kind.SALE).strip().lower()
    if kind not in Booking.Kind.values:
        return Response({"ok": False, "error": "kind must be sale or purchase."}, status=status.HTTP_400_BAD_REQUEST)
    product = Product.objects.filter(pk=product_id).select_related("unit").first()
    if product is None:
        return Response({"ok": False, "error": "No such product."}, status=status.HTTP_404_NOT_FOUND)
    options = rules.options_for(
        party_id, kind, product,
        exclude_bill_id=_int("exclude_bill") or None,
        exclude_purchase_id=_int("exclude_purchase") or None,
        mode=str(request.query_params.get("mode") or "").strip(),
        exclude_mode=str(request.query_params.get("exclude_mode") or "").strip(),
    )
    for opt in options:
        opt["date"] = opt["date"].isoformat()
        for key in ("qty", "remaining", "rate"):
            opt[key] = _dec(opt[key])
    return Response({
        "ok": True, "stage": product.stage, "unit": product.unit.code if product.unit_id else "",
        "options": options,
    })
