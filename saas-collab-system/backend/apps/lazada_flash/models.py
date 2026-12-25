from django.db import models


class LazadaRule(models.Model):
    run_count = models.PositiveSmallIntegerField(default=4, db_default=4)
    run_state = models.CharField(max_length=12, default="enabled", db_default="enabled")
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


class LazadaFlashPlan(models.Model):
    tenant_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    name = models.CharField(max_length=100)
    timezone = models.CharField(max_length=40, default="Asia/Manila")
    schedule = models.JSONField(default=list)
    rule_config = models.JSONField(default=dict)
    notification = models.JSONField(default=dict)
    enabled = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)
    next_due_at = models.DateTimeField(null=True)
    legacy_store_id = models.PositiveBigIntegerField(null=True)
    last_tick = models.CharField(max_length=16, blank=True)

    class Meta:
        indexes = [models.Index(fields=["tenant_id", "enabled", "next_due_at"], name="lz_plan_due")]
        constraints = [models.UniqueConstraint(fields=["tenant_id", "legacy_store_id"], name="lz_plan_legacy")]


class LazadaFlashPlanStore(models.Model):
    plan = models.ForeignKey(LazadaFlashPlan, on_delete=models.CASCADE, related_name="members")
    store_id = models.PositiveBigIntegerField(db_index=True)
    rule_override = models.JSONField(default=dict)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plan", "store_id"], name="lz_plan_store")]


class LazadaFlashBatch(models.Model):
    tenant_id = models.PositiveBigIntegerField()
    plan = models.ForeignKey(LazadaFlashPlan, null=True, on_delete=models.PROTECT)
    plan_version = models.PositiveIntegerField(null=True)
    actor_id = models.PositiveBigIntegerField()
    trigger = models.CharField(max_length=16)
    request_id = models.CharField(max_length=80)
    payload_hash = models.CharField(max_length=64)
    due_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    snapshot = models.JSONField(default=dict)
    parent_batch = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="preparing")
    notify_status = models.CharField(max_length=16, default="none")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant_id", "request_id"], name="lz_batch_request"),
        ]
        indexes = [models.Index(fields=["tenant_id", "created_at"], name="lz_batch_list")]


class LazadaFlashStoreTask(models.Model):
    ordinal = models.PositiveSmallIntegerField(default=1)
    tenant_id = models.PositiveBigIntegerField()
    batch = models.ForeignKey(LazadaFlashBatch, on_delete=models.PROTECT, related_name="tasks")
    store_id = models.PositiveBigIntegerField(db_index=True)
    snapshot = models.JSONField(default=dict)
    snapshot_version = models.PositiveIntegerField(default=1)
    prepared_at = models.DateTimeField(null=True)
    rpa_task = models.CharField(max_length=64, null=True)
    deadline = models.DateTimeField(null=True)
    state = models.CharField(max_length=24, default="preparing", db_index=True)
    reason = models.CharField(max_length=64, blank=True)
    counts = models.JSONField(default=dict)
    attempt_no = models.PositiveIntegerField(default=0)
    result_digest = models.CharField(max_length=64, blank=True)
    receipt_id = models.CharField(max_length=64, blank=True)
    finished_at = models.DateTimeField(null=True)
    step_code = models.CharField(max_length=32, blank=True)
    cancel_requested = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["batch", "store_id", "ordinal"], name="lz_batch_store_slot"),
            models.UniqueConstraint(fields=["tenant_id", "rpa_task"], name="lz_business_rpa"),
        ]


class LazadaFlashDifference(models.Model):
    store_task = models.ForeignKey(LazadaFlashStoreTask, on_delete=models.PROTECT, related_name="differences")
    sku_id = models.CharField(max_length=64)
    field = models.CharField(max_length=16)
    expected = models.JSONField(null=True)
    actual = models.JSONField(null=True)
    reason = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["store_task", "sku_id", "field"], name="lz_difference")]
