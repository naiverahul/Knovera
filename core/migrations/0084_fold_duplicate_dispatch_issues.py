"""Drop extra packing Issue rows 0083 appended on the same slip."""

from django.db import migrations


def forwards(apps, schema_editor):
    # Uses live models; on a fresh database there is nothing to fold, and the
    # live Party may already carry columns added by later migrations.
    if not apps.get_model("core", "Dispatch").objects.filter(gated_at__isnull=False).exists():
        return
    from core.returnable import fold_duplicate_dispatch_issues

    fold_duplicate_dispatch_issues()


def backwards(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0083_fold_packing_adjust_into_issue"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
