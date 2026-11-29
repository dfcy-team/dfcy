from decimal import Decimal

from django.db import migrations, models
from django.db.models import Sum


def backfill_cny_snapshots(apps, schema_editor):
    Request = apps.get_model('supply_chain', 'SupplyPaymentRequest')
    Batch = apps.get_model('supply_chain', 'SupplyPaymentBatch')
    Payment = apps.get_model('supply_chain', 'PaymentRecord')
    alias = schema_editor.connection.alias
    requests = Request.objects.using(alias).filter(currency='CNY', exchange_rate__isnull=True)
    for row in requests.iterator():
        row.exchange_rate = Decimal('1')
        row.cny_amount = row.amount
        row.save(update_fields=['exchange_rate', 'cny_amount'], using=alias)
    batches = Batch.objects.using(alias).filter(currency='CNY', exchange_rate__isnull=True)
    for row in batches.iterator():
        total = row.lines.using(alias).aggregate(total=Sum('amount'))['total'] or Decimal('0')
        row.exchange_rate = Decimal('1')
        row.cny_amount = total
        row.save(update_fields=['exchange_rate', 'cny_amount'], using=alias)
    payments = Payment.objects.using(alias).filter(exchange_rate__isnull=True)
    for row in payments.iterator():
        if (row.account_snapshot or {}).get('currency') == 'CNY':
            row.exchange_rate = Decimal('1')
            row.cny_amount = row.amount
            row.save(update_fields=['exchange_rate', 'cny_amount'], using=alias)


class Migration(migrations.Migration):
    dependencies = [('supply_chain', '0083_wms_document_links')]
    operations = [
        migrations.AddField('supplypaymentrequest', 'exchange_rate', models.DecimalField(blank=True, decimal_places=8, max_digits=20, null=True)),
        migrations.AddField('supplypaymentrequest', 'cny_amount', models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True)),
        migrations.AddField('supplypaymentbatch', 'exchange_rate', models.DecimalField(blank=True, decimal_places=8, max_digits=20, null=True)),
        migrations.AddField('supplypaymentbatch', 'cny_amount', models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True)),
        migrations.AddField('paymentrecord', 'exchange_rate', models.DecimalField(blank=True, decimal_places=8, max_digits=20, null=True)),
        migrations.AddField('paymentrecord', 'cny_amount', models.DecimalField(blank=True, decimal_places=4, max_digits=24, null=True)),
        migrations.RunPython(backfill_cny_snapshots, migrations.RunPython.noop),
    ]
