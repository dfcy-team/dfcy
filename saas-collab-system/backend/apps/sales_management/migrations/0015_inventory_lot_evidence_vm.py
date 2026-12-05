import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
class Migration(migrations.Migration):
    dependencies=[('sales_management','0014_inventory_followup_vm'),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[migrations.CreateModel(name='InventoryLotEvidence',fields=[
        ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
        ('warehouse_id',models.PositiveBigIntegerField()),('internal_sku_id',models.PositiveBigIntegerField()),
        ('source_key',models.CharField(max_length=160)),('evidence_hash',models.CharField(max_length=64)),
        ('evidence_reference',models.CharField(max_length=500)),('source_type',models.CharField(max_length=40)),
        ('as_of_date',models.DateField()),('lots',models.JSONField()),('created_at',models.DateTimeField(auto_now_add=True)),
        ('tenant',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to='tenants.tenant')),
        ('created_by',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to=settings.AUTH_USER_MODEL)),
    ],options={'indexes':[models.Index(fields=['tenant','warehouse_id','internal_sku_id','-as_of_date'],name='inv_lot_current_idx')],'ordering':['-as_of_date','-created_at','-pk'],'constraints':[models.UniqueConstraint(fields=('tenant','warehouse_id','internal_sku_id','source_key'),name='inventory_lot_source_unique')]})]
