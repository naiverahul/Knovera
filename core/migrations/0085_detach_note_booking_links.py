"""Debit and credit notes must not keep a booking-line link."""

from django.db import migrations


def forwards(apps, schema_editor):
    from core.models import Booking

    Booking.detach_note_draws()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0084_fold_duplicate_dispatch_issues"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
