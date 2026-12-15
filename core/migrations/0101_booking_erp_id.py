from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0100_bill_sale_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='booking',
            name='erp_id',
            field=models.BigIntegerField(blank=True, editable=False, help_text='Orflax ERP supplier booking this PO mirrors. The ERP owns qty, rate and date.', null=True, unique=True),
        ),
    ]
