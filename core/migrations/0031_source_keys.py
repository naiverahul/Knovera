"""Source keys for records carried in from a previous accounting package.

Only the data-migration importer writes these. Dropping this migration (and the
``source_ref`` fields it adds) removes every trace of the migration tooling.
"""

from django.db import migrations, models

HELP = (
    "Key this record had in the accounting package it was migrated from. "
    "Set by the migration importer; never typed in the UI."
)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0030_user_access"),
    ]

    operations = [
        migrations.AddField(
            model_name="party",
            name="source_ref",
            field=models.CharField(
                blank=True, editable=False, help_text=HELP,
                max_length=32, null=True, unique=True,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="source_ref",
            field=models.CharField(
                blank=True, editable=False, help_text=HELP,
                max_length=32, null=True, unique=True,
            ),
        ),
        migrations.AddField(
            model_name="bill",
            name="source_ref",
            field=models.CharField(
                blank=True, editable=False, help_text=HELP,
                max_length=32, null=True, unique=True,
            ),
        ),
        migrations.AddField(
            model_name="purchase",
            name="source_ref",
            field=models.CharField(
                blank=True, editable=False, help_text=HELP,
                max_length=32, null=True, unique=True,
            ),
        ),
        migrations.AddField(
            model_name="partyvoucher",
            name="source_ref",
            field=models.CharField(
                blank=True, editable=False, help_text=HELP,
                max_length=32, null=True, unique=True,
            ),
        ),
        migrations.AddField(
            model_name="stockledger",
            name="source_ref",
            field=models.CharField(
                blank=True, db_index=True, default="", editable=False,
                help_text=HELP, max_length=32,
            ),
        ),
    ]
