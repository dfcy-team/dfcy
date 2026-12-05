from django.conf import settings
from django.db import models

from apps.tenants.models import Tenant


class InventoryFollowup(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "待处理"
        IN_PROGRESS = "in_progress", "处理中"
        COMPLETED = "completed", "已完成"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="inventory_followups")
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    site_code = models.CharField(max_length=8)
    warehouse_id = models.PositiveBigIntegerField(null=True, blank=True)
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="inventory_followups")
    reference_no = models.CharField(max_length=100, blank=True)
    note = models.TextField(blank=True)
    events = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_inventory_followups")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        indexes = [models.Index(fields=["tenant", "status", "updated_at"], name="sales_mgmt_tenant__ae3382_idx")]
