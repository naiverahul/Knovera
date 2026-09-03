from django.db import migrations

NEW_KEYS = [
    "expenses",
    "electricity",
    "employees",
    "sales_persons",
    "report.expenses",
    "notif.electricity",
    "notif.salary",
]


def grant_expense_keys(apps, schema_editor):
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
        ("core", "0040_expense_module"),
    ]

    operations = [
        migrations.RunPython(grant_expense_keys, migrations.RunPython.noop),
    ]
