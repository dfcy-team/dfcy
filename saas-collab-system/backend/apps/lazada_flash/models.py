from django.db import models


class LazadaRule(models.Model):
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    store = models.OneToOneField("masterdata.StoreMaster", on_delete=models.PROTECT)
    discount_percent = models.PositiveSmallIntegerField(default=5)
    stock = models.PositiveIntegerField(default=5)
    hours = models.JSONField()
    version = models.PositiveIntegerField(default=0)


class LazadaAutomation(models.Model):
    store_id = models.PositiveBigIntegerField(primary_key=True)
    tenant_id = models.PositiveBigIntegerField(db_index=True)
    operator_id = models.PositiveBigIntegerField()
    version = models.PositiveIntegerField(default=0)
    enabled = models.BooleanField(default=False)
    schedules = models.JSONField(default=list)
    mode = models.CharField(max_length=12, default="disabled")
    recipients = models.JSONField(default=list)
    fallback = models.JSONField(default=list)
    last_tick = models.CharField(max_length=16, blank=True)
