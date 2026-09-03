from django.db import migrations

NEW_KEYS = ["report.purchase"]


def grant_purchase_analysis(apps, schema_editor):
    UserAccess = apps.get_model("core", "UserAccess")
    for ua in UserAccess.objects.all():
        keys = list(ua.keys or [])
        if "purchases" not in keys and "dashboard" not in keys:
            continue
        changed = False
        for key in NEW_KEYS:
            if key not in keys:
                keys.append(key)
                changed = True
        if changed:
            ua.keys = keys
            ua.save(update_fields=["keys"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0041_grant_expense_access"),
    ]

    operations = [
        migrations.RunPython(grant_purchase_analysis, migrations.RunPython.noop),
    ]
