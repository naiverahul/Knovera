"""REST endpoints for the scale agent, the gate mobile app, and backup.sh."""

from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import BackupRun, Bill, Dispatch, EntryBatch, EntryMode, WeighLine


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


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def gate_scan(request):
    """Gate app posts the QR token from a dispatch slip. Stock is reduced once."""
    token = request.data.get("qr_token", "")
    try:
        dispatch = Dispatch.objects.get(qr_token=token)
    except Dispatch.DoesNotExist:
        return Response({"ok": False, "error": "Unknown slip QR."}, status=status.HTTP_404_NOT_FOUND)

    try:
        reduced = dispatch.gate_scan(user=request.user)
    except ValidationError as exc:
        return Response({"ok": False, "error": exc.messages}, status=status.HTTP_409_CONFLICT)

    return Response(
        {
            "ok": True,
            "already_gated": not reduced,
            "slip_no": dispatch.slip_no,
            "party": dispatch.party.name,
            "vehicle": dispatch.vehicle_number,
        }
    )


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
