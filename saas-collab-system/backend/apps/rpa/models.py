from django.db import models
from django.conf import settings
from django.db.models.functions import Concat

from apps.tenants.models import Tenant


class RPATool(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_tools")
    name = models.CharField(max_length=100)
    code = models.SlugField(max_length=80)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uniq_rpa_tool_code_per_tenant"),
        ]

    def __str__(self):
        return self.name


class RPAAgent(models.Model):
    client_version = models.CharField(max_length=32, blank=True, db_default="")
    capabilities = models.JSONField(default=list, null=True)
    capacity = models.PositiveIntegerField(default=1, db_default=1)
    identity_version = models.PositiveIntegerField(default=0, db_default=0)
    device_digest = models.CharField(max_length=64, blank=True, db_default="")
    revoked_at = models.DateTimeField(null=True)
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"
        DISABLED = "disabled", "Disabled"

    class ExecutionMode(models.TextChoices):
        MOCK = "mock", "Mock"
        DRY_RUN = "dry_run", "Dry run"
        PRODUCTION = "production", "Production"
        PRODUCTION_DISABLED = "production_disabled", "Production disabled"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_agents")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="rpa_agent",
    )
    name = models.CharField(max_length=100)
    token_hash = models.CharField(max_length=128)
    device_fingerprint = models.CharField(max_length=128, blank=True)
    ip_whitelist = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    execution_mode = models.CharField(
        max_length=30,
        choices=ExecutionMode.choices,
        default=ExecutionMode.DRY_RUN,
    )
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "name"]

    def __str__(self):
        return self.name


class BigSellerAccount(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="big_seller_accounts")
    name = models.CharField(max_length=100)
    account_identifier = models.CharField(max_length=100)
    credential_ref = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tenant_id", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "account_identifier"], name="uniq_bigseller_account_per_tenant"),
        ]

    def __str__(self):
        return self.name


class RPATask(models.Model):
    protocol_version = models.PositiveIntegerField(null=True)
    action = models.ForeignKey("RPAAction", null=True, on_delete=models.PROTECT)
    store_id = models.CharField(max_length=64, null=True)
    not_before = models.DateTimeField(null=True)
    deadline = models.DateTimeField(null=True)
    wait_reason = models.CharField(max_length=64, blank=True, db_default="")
    delivery_state = models.CharField(max_length=32, blank=True, db_default="")
    dedupe_key = models.CharField(max_length=160, null=True)
    origin = models.JSONField(default=dict, null=True)
    cancel_requested = models.BooleanField(default=False, db_default=False)
    class ExecutionMode(models.TextChoices):
        MOCK = "mock", "Mock"
        DRY_RUN = "dry_run", "Dry run"
        PRODUCTION = "production", "Production"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CLAIMED = "claimed", "Claimed"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        RETRYING = "retrying", "Retrying"
        MANUAL_REQUIRED = "manual_required", "Manual required"
        CANCELLED = "cancelled", "Cancelled"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_tasks")
    task_type = models.CharField(max_length=80)
    business_type = models.CharField(max_length=80)
    business_id = models.CharField(max_length=80)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING)
    execution_mode = models.CharField(max_length=20, choices=ExecutionMode.choices, default=ExecutionMode.DRY_RUN)
    priority = models.IntegerField(default=0)
    payload = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    screenshot_url = models.URLField(blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    max_retry_count = models.PositiveIntegerField(default=3)
    claimed_by = models.ForeignKey(
        RPAAgent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="claimed_tasks",
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    manual_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_rpa_manual_tasks",
    )
    manual_reason = models.TextField(blank=True)
    manual_assigned_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-priority", "created_at"]
        constraints = [models.UniqueConstraint(fields=["tenant", "dedupe_key"], name="rpa_unique_submission")]
        indexes = [
            models.Index(fields=["tenant", "protocol_version", "status", "not_before", "priority"], name="rpa_v2_queue"),
            models.Index(fields=["tenant", "status"], name="idx_rpa_task_tenant_status"),
            models.Index(fields=["business_type", "business_id"], name="idx_rpa_task_business_ref"),
        ]

    def __str__(self):
        return f"{self.task_type}:{self.business_type}:{self.business_id}"


class RPATaskStepLog(models.Model):
    attempt = models.ForeignKey("RPATaskAttempt", null=True, on_delete=models.CASCADE)
    seq = models.PositiveIntegerField(null=True)
    progress = models.JSONField(default=dict, null=True)
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_task_step_logs")
    task = models.ForeignKey(RPATask, on_delete=models.CASCADE, related_name="step_logs")
    step_name = models.CharField(max_length=100)
    status = models.CharField(max_length=20, choices=Status.choices)
    message = models.TextField(blank=True)
    screenshot_url = models.URLField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [models.UniqueConstraint(fields=["attempt", "seq"], name="rpa_event_seq")]

    def __str__(self):
        return f"{self.task_id}:{self.step_name}"


class RPATaskAttempt(models.Model):
    lease_until = models.DateTimeField(null=True)
    generation = models.UUIDField(null=True)
    claim_id = models.CharField(max_length=96, null=True)
    versions = models.JSONField(default=dict, null=True)
    result_digest = models.CharField(max_length=64, blank=True, db_default="")
    receipt_id = models.CharField(max_length=128, null=True)
    received_at = models.DateTimeField(null=True)
    conflict = models.BooleanField(default=False, db_default=False)
    class Status(models.TextChoices):
        CLAIMED = "claimed", "Claimed"
        RUNNING = "running", "Running"
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        RETRYING = "retrying", "Retrying"
        MANUAL_REQUIRED = "manual_required", "Manual required"
        CANCELLED = "cancelled", "Cancelled"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_task_attempts")
    task = models.ForeignKey(RPATask, on_delete=models.CASCADE, related_name="attempts")
    attempt_no = models.PositiveIntegerField()
    agent = models.ForeignKey(RPAAgent, on_delete=models.PROTECT, related_name="task_attempts")
    started_at = models.DateTimeField()
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.CLAIMED)
    failed_step = models.CharField(max_length=120, blank=True)
    last_success_step = models.CharField(max_length=120, blank=True)
    masked_error = models.TextField(blank=True)
    manual_required = models.BooleanField(default=False)

    class Meta:
        ordering = ["task_id", "attempt_no"]
        constraints = [
            models.UniqueConstraint(fields=["task", "attempt_no"], name="uniq_rpa_task_attempt_no"),
            models.UniqueConstraint(fields=["agent", "claim_id"], name="rpa_claim_request"),
        ]

    def __str__(self):
        return f"{self.task_id}:{self.attempt_no}"


class RPAEvidence(models.Model):
    class EvidenceType(models.TextChoices):
        SCREENSHOT = "screenshot", "Screenshot"
        PAGE_SNAPSHOT = "page_snapshot", "Page snapshot"
        LOG_REFERENCE = "log_reference", "Log reference"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_evidence")
    task = models.ForeignKey(RPATask, on_delete=models.CASCADE, related_name="evidence")
    attempt = models.ForeignKey(
        RPATaskAttempt,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="evidence",
    )
    evidence_type = models.CharField(max_length=30, choices=EvidenceType.choices)
    placeholder_url = models.CharField(max_length=255)
    payload_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(placeholder_url__startswith="demo")
                    | models.Q(placeholder_url__startswith="example")
                    | models.Q(placeholder_url__startswith="local-placeholder")
                ),
                name="rpa_evidence_placeholder_only",
            ),
        ]


class RPAAccountLock(models.Model):
    class LockStatus(models.TextChoices):
        HELD = "held", "Held"
        RELEASED = "released", "Released"
        EXPIRED = "expired", "Expired"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_account_locks")
    platform = models.CharField(max_length=40)
    account_alias = models.CharField(max_length=120)
    task = models.ForeignKey(RPATask, on_delete=models.CASCADE, related_name="account_locks")
    lock_status = models.CharField(max_length=20, choices=LockStatus.choices, default=LockStatus.HELD)
    held_lock_key = models.GeneratedField(
        expression=models.Case(
            models.When(
                lock_status=LockStatus.HELD,
                then=Concat("platform", models.Value("\x1f"), "account_alias"),
            ),
            default=models.Value(None),
            output_field=models.CharField(max_length=161),
        ),
        output_field=models.CharField(max_length=161),
        db_persist=True,
        null=True,
    )
    acquired_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["tenant_id", "platform", "account_alias", "-acquired_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "held_lock_key"],
                name="uniq_held_rpa_platform_account",
            ),
        ]


class RPAPageSignature(models.Model):
    class DetectedStatus(models.TextChoices):
        STABLE = "stable", "Stable"
        CHANGED = "changed", "Changed"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="rpa_page_signatures")
    platform = models.CharField(max_length=40)
    page_type = models.CharField(max_length=80)
    signature_hash = models.CharField(max_length=128)
    detected_status = models.CharField(
        max_length=20,
        choices=DetectedStatus.choices,
        default=DetectedStatus.STABLE,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tenant_id", "platform", "page_type", "-created_at"]


class RPAModule(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    code = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    owner_id = models.PositiveBigIntegerField()
    version = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("tenant", "code")


class RPAAction(models.Model):
    module = models.ForeignKey(RPAModule, on_delete=models.CASCADE)
    code = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    min_version = models.CharField(max_length=32, default="2.0.0")
    schema_version = models.PositiveIntegerField(default=1)
    risk = models.CharField(max_length=20, default="preview")
    version = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("module", "code")


class RPAAgentGrant(models.Model):
    agent = models.ForeignKey(RPAAgent, on_delete=models.CASCADE)
    action = models.ForeignKey(RPAAction, on_delete=models.CASCADE)
    enabled = models.BooleanField(default=False)
    granted_by_id = models.PositiveBigIntegerField()
    version = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("agent", "action")


class RPAStoreBinding(models.Model):
    agent = models.ForeignKey(RPAAgent, on_delete=models.CASCADE)
    store_id = models.CharField(max_length=64)
    platform = models.CharField(max_length=32, default="lazada")
    environment_ref = models.CharField(max_length=120, null=True)
    seller_ref = models.CharField(max_length=120)
    verified_at = models.DateTimeField(null=True)
    status = models.CharField(max_length=20, default="pending")
    version = models.PositiveIntegerField(default=1)
    history = models.JSONField(default=list)
    takeover = models.BooleanField(default=False)

    class Meta:
        unique_together = [("agent", "store_id"), ("agent", "environment_ref")]


class RPADispatchPolicy(models.Model):
    action = models.ForeignKey(RPAAction, on_delete=models.CASCADE)
    scope_key = models.CharField(max_length=80, default="default")
    mode = models.CharField(max_length=16, default="auto")
    target_agent = models.ForeignKey(RPAAgent, null=True, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ("action", "scope_key")


class RPADevicePairing(models.Model):
    agent = models.ForeignKey(RPAAgent, on_delete=models.CASCADE)
    issued_by_id = models.PositiveBigIntegerField()
    digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)
