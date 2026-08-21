from django.db import migrations, models


def backfill_from_roles(apps, schema_editor):
    User = apps.get_model("auth", "User")
    UserAccess = apps.get_model("core", "UserAccess")
    from core.access import GATE_KEYS, OFFICE_KEYS

    office = set(OFFICE_KEYS)
    gate = list(GATE_KEYS)
    for user in User.objects.all():
        names = set(user.groups.values_list("name", flat=True))
        if user.is_superuser or "Owner" in names:
            keys = []
        elif "Office" in names:
            keys = sorted(office)
        elif "Gate" in names:
            keys = gate
        else:
            keys = []
        UserAccess.objects.update_or_create(user_id=user.pk, defaults={"keys": keys})


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0029_two_factor_and_devices"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.CreateModel(
            name="UserAccess",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("keys", models.JSONField(blank=True, default=list)),
                ("user", models.OneToOneField(on_delete=models.CASCADE, related_name="access_profile", to="auth.user")),
            ],
        ),
        migrations.RunPython(backfill_from_roles, noop),
    ]
