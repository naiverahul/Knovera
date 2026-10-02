"""Mark sale bookings fulfilled when their copper leftover is already zero."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.models import Booking

    ids = list(
        Booking.objects.filter(kind=Booking.Kind.SALE)
        .exclude(status__in=(Booking.Status.DRAFT, Booking.Status.CANCELLED))
        .values_list("pk", flat=True)
    )
    Booking.refresh_status_ids(ids)


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0085_detach_note_booking_links"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
