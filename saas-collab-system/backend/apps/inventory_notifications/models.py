import uuid
from django.conf import settings
from django.db import models
class GeneralSetting(models.Model):
    tenant=models.OneToOneField('tenants.Tenant',on_delete=models.CASCADE)
    revision=models.PositiveIntegerField(default=1)
    updated_at=models.DateTimeField(auto_now=True)
    age_warning_days=models.PositiveIntegerField(default=180)
    turnover_warning_days=models.PositiveIntegerField(default=90)
class Reminder(models.Model):
    tenant=models.ForeignKey('tenants.Tenant',on_delete=models.CASCADE)
    creator=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    name=models.CharField(max_length=100,default='有库存无销售SKU')
    enabled=models.BooleanField(default=False)
    recipient_mode=models.CharField(max_length=20,choices=[('manual','手动接收人'),('spu_owners','SPU负责人')],default='manual')
    days=models.PositiveIntegerField(default=30)
    country_codes=models.JSONField(default=list)
    interval_hours=models.PositiveIntegerField(default=24)
    next_run_at=models.DateTimeField()
    feishu_enabled=models.BooleanField(default=False)
    internal_enabled=models.BooleanField(default=True)
    recipients=models.ManyToManyField(settings.AUTH_USER_MODEL,related_name='inventory_reminders')
    next_retry_at=models.DateTimeField(null=True,blank=True)
    last_attempt_at=models.DateTimeField(null=True,blank=True)
    last_sent_at=models.DateTimeField(null=True,blank=True)
    last_error=models.CharField(max_length=300,blank=True)
class Report(models.Model):
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    reminder=models.ForeignKey(Reminder,on_delete=models.PROTECT)
    scheduled_at=models.DateTimeField()
    created_at=models.DateTimeField(auto_now_add=True)
    payload=models.JSONField(default=dict)
    recipient_ids=models.JSONField(default=list)
    spu_projection=models.JSONField(null=True,blank=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['reminder','scheduled_at'],name='inventory_reminder_slot_unique')]
class Delivery(models.Model):
    report=models.ForeignKey(Report,on_delete=models.CASCADE)
    recipient=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    channel=models.CharField(max_length=20)
    state=models.CharField(max_length=20,default='pending')
    first_attempt_at=models.DateTimeField(null=True,blank=True)
    provider_target_digest=models.CharField(max_length=64,blank=True,default='')
    attempts=models.PositiveIntegerField(default=0)
    next_attempt_at=models.DateTimeField(null=True,blank=True)
    sent_at=models.DateTimeField(null=True,blank=True)
    error=models.CharField(max_length=300,blank=True)
    issue=models.ForeignKey('issue_tracking.Issue',null=True,on_delete=models.SET_NULL)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['report','recipient','channel'],name='inventory_delivery_unique')]


class ReportSPUCase(models.Model):
    report=models.ForeignKey(Report,on_delete=models.PROTECT,related_name='spu_cases')
    group_key=models.CharField(max_length=80)
    issue=models.OneToOneField('issue_tracking.Issue',on_delete=models.PROTECT,related_name='inventory_spu_case')
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['report','group_key'],name='inventory_report_spu_case_unique')]
