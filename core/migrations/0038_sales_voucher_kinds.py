from decimal import Decimal

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0037_booking_commitment"),
    ]

    operations = [
        migrations.AlterField(
            model_name="bill",
            name="doc_type",
            field=models.CharField(
                choices=[
                    ("INV", "Sales invoice"),
                    ("SVC", "Service charges invoice"),
                    ("CRN", "Credit note"),
                    ("CRX", "Credit note (no stock)"),
                    ("DBN", "Sales debit note"),
                ],
                default="INV",
                max_length=3,
                verbose_name="Document",
            ),
        ),
        migrations.AlterField(
            model_name="bill",
            name="dispatch",
            field=models.OneToOneField(
                blank=True,
                help_text="Required for stock-out invoices. Empty for service / financial notes.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bill",
                to="core.dispatch",
            ),
        ),
        migrations.AddField(
            model_name="bill",
            name="gr_date",
            field=models.DateField(blank=True, null=True, verbose_name="G/R Date"),
        ),
        migrations.AddField(
            model_name="bill",
            name="order_no",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="bill",
            name="order_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bill",
            name="challan_no",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="bill",
            name="challan_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bill",
            name="salesman",
            field=models.CharField(blank=True, max_length=80, verbose_name="Sales Man"),
        ),
        migrations.AddField(
            model_name="bill",
            name="commission",
            field=models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=12),
        ),
        migrations.AddField(
            model_name="bill",
            name="due_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bill",
            name="packet",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name="bill",
            name="detail_notes",
            field=models.TextField(blank=True, verbose_name="Description"),
        ),
        migrations.AddField(
            model_name="bill",
            name="sales_account",
            field=models.CharField(
                blank=True, default="SALE A/C", max_length=80, verbose_name="Sales A/c",
            ),
        ),
        migrations.AddField(
            model_name="bill",
            name="is_cash",
            field=models.BooleanField(default=False, verbose_name="Cash Sales"),
        ),
        migrations.AddField(
            model_name="bill",
            name="declared_amount",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0"),
                help_text="Header amount for financial-only credit / debit notes.",
                max_digits=14,
                verbose_name="Amount",
            ),
        ),
        migrations.AddField(
            model_name="bill",
            name="apply_round_off",
            field=models.BooleanField(default=True, verbose_name="Round Off"),
        ),
        migrations.AlterField(
            model_name="bill",
            name="transporter",
            field=models.CharField(blank=True, max_length=120, verbose_name="Transport"),
        ),
        migrations.AddField(
            model_name="stockledger",
            name="bill",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="stock_rows",
                to="core.bill",
            ),
        ),
        migrations.AlterField(
            model_name="stockledger",
            name="reason",
            field=models.CharField(
                choices=[
                    ("production", "Production entry"),
                    ("raw_consumption", "Raw material consumed (BOM)"),
                    ("dispatch", "Dispatch (gate scan)"),
                    ("adjustment", "Manual adjustment"),
                    ("raw_purchase", "Raw material received"),
                    ("sales_return", "Sales credit note return"),
                ],
                max_length=20,
            ),
        ),
    ]
