# Custom Orflax booking: workflow mode + optional raw-material / processing capture.

import django.core.validators
import django.db.models.deletion
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0052_merge_gate_scan_event'),
    ]

    operations = [
        migrations.AddField(
            model_name='booking',
            name='mode',
            field=models.CharField(choices=[('cust_fg', 'Customer — finished good only'), ('cust_full', 'Customer — raw material + processing'), ('supplier', 'Supplier — raw material')], default='cust_fg', help_text='Custom-booking workflow: which optional sections apply.', max_length=12),
        ),
        migrations.CreateModel(
            name='BookingMaterial',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('qty', models.DecimalField(decimal_places=3, max_digits=12, validators=[django.core.validators.MinValueValidator(Decimal('0.001'))])),
                ('rate', models.DecimalField(decimal_places=2, default=Decimal('0'), max_digits=12)),
                ('booking', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='materials', to='core.booking')),
                ('product', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='booking_materials', to='core.product')),
            ],
            options={
                'ordering': ['id'],
            },
        ),
        migrations.CreateModel(
            name='BookingProcessing',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(blank=True, max_length=160)),
                ('qty', models.DecimalField(decimal_places=3, default=Decimal('0'), max_digits=12)),
                ('rate', models.DecimalField(decimal_places=2, default=Decimal('0'), max_digits=12)),
                ('cost', models.DecimalField(decimal_places=2, default=Decimal('0'), max_digits=12)),
                ('booking', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='processings', to='core.booking')),
            ],
            options={
                'verbose_name_plural': 'booking processing',
                'ordering': ['id'],
            },
        ),
    ]
