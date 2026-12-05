from django.db import models
class InventoryPublishedBatch(models.Model):
    published=models.BooleanField(default=False)
    platform=models.CharField(max_length=40)
    def save(self,*args,**kwargs):
        if not self._state.adding:raise ValueError('Published batch facts are append-only')
        return super().save(*args,**kwargs)
    tenant_id=models.PositiveBigIntegerField()
    warehouse_id=models.PositiveBigIntegerField()
    source_run=models.ForeignKey('integrations.SyncRun',on_delete=models.PROTECT)
    completed_at=models.DateTimeField()
    published_at=models.DateTimeField(auto_now_add=True)
    evidence_reference=models.CharField(max_length=500)
    row_count=models.PositiveIntegerField()
    content_hash=models.CharField(max_length=64)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['tenant_id','warehouse_id','source_run'],name='inv_published_run_unique')]
        indexes=[models.Index(fields=['tenant_id','platform','warehouse_id','-completed_at'],name='inv_batch_scope_time')]
class InventoryPublishedRow(models.Model):
    def save(self,*args,**kwargs):
        if not self._state.adding:raise ValueError('Published rows are immutable')
        return super().save(*args,**kwargs)
    batch=models.ForeignKey(InventoryPublishedBatch,on_delete=models.PROTECT,related_name='rows')
    source_sku=models.CharField(max_length=191)
    internal_sku_id=models.PositiveBigIntegerField(null=True)
    payload=models.JSONField()
    class Meta:
        constraints=[models.UniqueConstraint(fields=['batch','source_sku'],name='inv_batch_sku_unique')]
        indexes=[models.Index(fields=['batch','internal_sku_id'],name='inv_batch_internal_sku')]

class InventoryBatchBuildAttempt(models.Model):
    tenant_id=models.PositiveBigIntegerField()
    warehouse_id=models.PositiveBigIntegerField()
    source_run_id=models.PositiveBigIntegerField()
    status=models.CharField(max_length=20)
    created_at=models.DateTimeField(auto_now_add=True)
    error_code=models.CharField(max_length=80,blank=True)
    class Meta:
        indexes=[models.Index(fields=['tenant_id','warehouse_id','-created_at'],name='inv_batch_attempt_recent')]
