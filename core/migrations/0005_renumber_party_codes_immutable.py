from django.db import migrations, models


def renumber_party_codes(apps, schema_editor):
    """Normalize all party codes to CUST000001… / SUP000001… (immutable going forward)."""
    Party = apps.get_model("core", "Party")

    for i, p in enumerate(Party.objects.all().order_by("id"), start=1):
        p.code = f"TMP{i:08d}"
        p.save(update_fields=["code"])

    cust_n = 0
    for p in Party.objects.filter(party_type__in=["customer", "both"]).order_by("id"):
        cust_n += 1
        p.code = f"CUST{cust_n:06d}"
        p.save(update_fields=["code"])

    sup_n = 0
    for p in Party.objects.filter(party_type="supplier").order_by("id"):
        sup_n += 1
        p.code = f"SUP{sup_n:06d}"
        p.save(update_fields=["code"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_party_code_unique_key"),
    ]

    operations = [
        migrations.RunPython(renumber_party_codes, noop_reverse),
        migrations.AlterField(
            model_name="party",
            name="code",
            field=models.CharField(
                help_text="Unique immutable code. Auto CUST000001 / SUP000001 — never changed after create.",
                max_length=32,
                unique=True,
            ),
        ),
    ]
