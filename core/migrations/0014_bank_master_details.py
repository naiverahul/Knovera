from django.db import migrations, models


def fill_bank_codes_and_names(apps, schema_editor):
    BankAccount = apps.get_model("core", "BankAccount")
    seq = 1
    for bank in BankAccount.objects.order_by("id"):
        if not bank.bank_name:
            bank.bank_name = bank.name or f"Bank {bank.id}"
        if not (bank.code or "").strip():
            bank.code = f"BNK{seq:06d}"
            seq += 1
        else:
            # keep existing; bump seq past it
            if bank.code.startswith("BNK") and bank.code[3:].isdigit():
                seq = max(seq, int(bank.code[3:]) + 1)
        bank.save(update_fields=["bank_name", "code"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_receipt_bill_adjust_purchase"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="bankaccount",
            options={
                "ordering": ["sort_order", "name"],
                "verbose_name": "Bank account",
                "verbose_name_plural": "Bank accounts",
            },
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="account_type",
            field=models.CharField(
                blank=True, default="", help_text="e.g. Current / Savings.", max_length=20
            ),
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="bank_name",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Bank name, e.g. Canara Bank.",
                max_length=80,
            ),
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="branch",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="code",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Unique immutable code. Auto BNK000001 — never changed after create.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="holder_name",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="bankaccount",
            name="ifsc",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AlterField(
            model_name="bankaccount",
            name="account_no",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AlterField(
            model_name="bankaccount",
            name="name",
            field=models.CharField(
                help_text="Account label you choose (shown in Cash/Bank dropdown).",
                max_length=80,
            ),
        ),
        migrations.RunPython(fill_bank_codes_and_names, noop),
        migrations.AlterField(
            model_name="bankaccount",
            name="code",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Unique immutable code. Auto BNK000001 — never changed after create.",
                max_length=20,
                unique=True,
            ),
        ),
    ]
