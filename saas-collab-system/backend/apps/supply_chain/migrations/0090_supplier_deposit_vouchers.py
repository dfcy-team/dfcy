from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [('supply_chain', '0089_inbound_todo_recipients')]
    operations = [
        migrations.AddField(model_name='paymentvoucher', name='supplier_deposit', field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='vouchers', to='supply_chain.supplierdepositentry')),
        migrations.RemoveConstraint(model_name='paymentvoucher', name='sc2_voucher_one_parent'),
        migrations.AddConstraint(model_name='paymentvoucher', constraint=models.CheckConstraint(condition=(models.Q(settlement_revision__isnull=False, payment__isnull=True, supplier_deposit__isnull=True) | models.Q(settlement_revision__isnull=True, payment__isnull=False, supplier_deposit__isnull=True) | models.Q(settlement_revision__isnull=True, payment__isnull=True, supplier_deposit__isnull=False)), name='sc2_voucher_one_parent')),
        migrations.AddConstraint(model_name='paymentvoucher', constraint=models.UniqueConstraint(fields=['tenant', 'supplier_deposit', 'idempotency_key'], name='sc2_voucher_deposit_key')),
    ]
