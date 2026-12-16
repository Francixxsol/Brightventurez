# Data Vault: prepaid voucher batches and individual redeemable vouchers.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [
        ('core', '0003_alter_pricetable_plan_type'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name='VoucherBatch',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reference', models.CharField(max_length=40, unique=True)),
                ('request_key', models.CharField(max_length=64, unique=True)),
                ('network', models.CharField(max_length=20)),
                ('plan_name', models.CharField(max_length=100)),
                ('quantity', models.PositiveIntegerField()),
                ('unit_price', models.DecimalField(decimal_places=2, max_digits=10)),
                ('total_amount', models.DecimalField(decimal_places=2, max_digits=12)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='voucher_batches', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='DataVoucher',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('code', models.CharField(max_length=40, unique=True)),
                ('pin_hash', models.CharField(max_length=128)),
                ('pin_changed', models.BooleanField(default=False)),
                ('network', models.CharField(max_length=20)),
                ('network_id', models.PositiveIntegerField()),
                ('plan_name', models.CharField(max_length=100)),
                ('plan_type', models.CharField(max_length=20)),
                ('plan_code', models.PositiveIntegerField()),
                ('duration', models.CharField(blank=True, default='', max_length=30)),
                ('amount_paid', models.DecimalField(decimal_places=2, max_digits=10)),
                ('status', models.CharField(choices=[('AVAILABLE', 'Available'), ('PROCESSING', 'Processing'), ('REDEEMED', 'Redeemed'), ('REVIEW', 'Under review')], db_index=True, default='AVAILABLE', max_length=20)),
                ('recipient_phone', models.CharField(blank=True, default='', max_length=20)),
                ('provider_reference', models.CharField(blank=True, default='', max_length=60)),
                ('provider_response', models.JSONField(blank=True, null=True)),
                ('purchased_at', models.DateTimeField(auto_now_add=True)),
                ('redeemed_at', models.DateTimeField(blank=True, null=True)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='vouchers', to='core.voucherbatch')),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='data_vouchers', to=settings.AUTH_USER_MODEL)),
                ('redeemed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='redeemed_data_vouchers', to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
