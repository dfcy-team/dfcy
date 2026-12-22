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
