from django.conf import settings
from django.db import models

class InventoryLotEvidence(models.Model):
    tenant = models.ForeignKey('tenants.Tenant', on_delete=models.PROTECT)
    warehouse_id = models.PositiveBigIntegerField()
    internal_sku_id = models.PositiveBigIntegerField()
    source_key = models.CharField(max_length=160)
    evidence_hash = models.CharField(max_length=64)
    evidence_reference = models.CharField(max_length=500)
    source_type = models.CharField(max_length=40)
    as_of_date = models.DateField()
    lots = models.JSONField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['tenant', 'warehouse_id', 'internal_sku_id', 'source_key'], name='inventory_lot_source_unique')]
        ordering = ['-as_of_date', '-created_at', '-pk']
        indexes = [models.Index(fields=['tenant','warehouse_id','internal_sku_id','-as_of_date'],name='inv_lot_current_idx')]

    def save(self, *args, **kwargs):
        if self.pk:
            from django.core.exceptions import ValidationError
            raise ValidationError('批次余额证据只能追加，不能覆盖修改。')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError('批次余额证据不能删除。')
