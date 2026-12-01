import hashlib
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.tenants.models import Tenant


class TikTokCommissionDaySnapshot(models.Model):
    """Verified pagination for one store-local day, separate from canonical affiliate orders."""
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT)
    business_date = models.DateField()
    timezone = models.CharField(max_length=64)
    currency = models.CharField(max_length=3)
    observed_at = models.DateTimeField()
    payload_hash = models.CharField(max_length=64)
    amount_complete = models.BooleanField(default=False)
    metrics = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("store", "business_date"), name="uniq_tk_commission_day"),
        ]


class TikTokAdvertisingDaySnapshot(models.Model):
    """Advertiser-local details, with campaign and dimension costs kept separate."""
    mapping = models.ForeignKey("integrations.TikTokAdsAdvertiserMapping", on_delete=models.PROTECT)
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT)
    external_shop_id = models.CharField(max_length=160)
    advertiser_id = models.CharField(max_length=64)
    business_date = models.DateField()
    timezone = models.CharField(max_length=64)
    currency = models.CharField(max_length=3)
    observed_at = models.DateTimeField()
    payload_hash = models.CharField(max_length=64)
    metrics = models.JSONField()
    report_totals = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("mapping", "business_date"), name="uniq_tk_adv_detail_day"),
        ]
        indexes = [
            models.Index(fields=("store", "business_date"), name="tk_adv_day_store_date"),
        ]


class TikTokWeeklyCaptureRun(models.Model):
    """One scheduled attempt per tenant and Beijing calendar day."""
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    schedule_date = models.DateField()
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True)
    status = models.CharField(max_length=24, default="running")
    units = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("tenant", "schedule_date"), name="uniq_tk_weekly_capture_date"),
        ]


class ReportAnalysisJob(models.Model):
    """Short-lived, owner-scoped aggregate snapshots; never raw business records."""
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    fingerprint = models.CharField(max_length=64)
    config = models.JSONField(default=dict)
    result = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=20, default="queued")
    worker_active = models.BooleanField(default=False)
    error = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["tenant", "requested_by", "fingerprint"], name="report_analysis_owner"), models.Index(fields=["expires_at"], name="report_analysis_expiry")]


class ReportAggregateBlock(models.Model):
    """Permission-fingerprinted monthly blocks of daily aggregates, not raw facts."""
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    cache_key = models.CharField(max_length=64, unique=True)
    result = models.JSONField(default=dict)
    expires_at = models.DateTimeField(db_index=True)


class MetricDefinitionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if "status" in kwargs:
            raise ValidationError("Metric definition lifecycle changes require the audited service.")
        immutable_updates = set(kwargs) & (MetricDefinition.IMMUTABLE_FIELDS | {"tenant"})
        if immutable_updates:
            raise ValidationError(
                f"Create a new metric definition version instead of updating: {', '.join(sorted(immutable_updates))}."
            )
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        if "status" in fields:
            raise ValidationError("Metric definition lifecycle changes require the audited service.")
        immutable_updates = set(fields) & MetricDefinition.IMMUTABLE_FIELDS
        if immutable_updates:
            raise ValidationError(
                f"Create new metric definition versions instead of updating: {', '.join(sorted(immutable_updates))}."
            )
        return super().bulk_update(objs, fields, batch_size=batch_size)

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Metric definitions must be created individually through the version service.")


class MetricDataPointManager(models.Manager):
    def bulk_create(self, objs, **kwargs):
        for obj in objs:
            obj.full_clean()
        return super().bulk_create(objs, **kwargs)

    def bulk_update(self, objs, fields, **kwargs):
        for obj in objs:
            obj.full_clean()
        return super().bulk_update(objs, fields, **kwargs)


class MetricDataPointQuerySet(models.QuerySet):
    OWNERSHIP_FIELDS = {
        "tenant",
        "tenant_id",
        "metric_definition",
        "metric_definition_id",
        "source_table",
        "source_record_id",
    }

    def update(self, **kwargs):
        ownership_updates = set(kwargs) & self.OWNERSHIP_FIELDS
        if ownership_updates:
            raise ValidationError(
                f"Use the metric ingestion service instead of updating: {', '.join(sorted(ownership_updates))}."
            )
        return super().update(**kwargs)


class SafeMetricDataPointManager(models.Manager.from_queryset(MetricDataPointQuerySet), MetricDataPointManager):
    pass


class MetricAggregateQuerySet(models.QuerySet):
    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Metric aggregates can only be created by the aggregation service.")

    def update(self, **kwargs):
        raise ValidationError("Metric aggregates can only be updated by the aggregation service.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Metric aggregates can only be updated by the aggregation service.")


class MetricDefinition(models.Model):
    class AggregationMethod(models.TextChoices):
        SUM = "sum", "Sum"
        COUNT = "count", "Count"
        AVERAGE = "average", "Average"
        LATEST = "latest", "Latest"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    class MissingDataPolicy(models.TextChoices):
        MARK_MISSING = "mark_missing", "Mark missing"
        REJECT = "reject", "Reject incomplete data"
        ZERO_FILL = "zero_fill", "Fill missing values with zero"

    IMMUTABLE_FIELDS = {
        "tenant_id",
        "metric_code",
        "name",
        "description",
        "formula",
        "aggregation_method",
        "source_tables",
        "supported_granularities",
        "allowed_dimensions",
        "permission_code",
        "allow_drill_down",
        "contains_sensitive_data",
        "missing_data_policy",
        "minimum_quality_rate",
        "allows_automated_decision",
        "version",
    }

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="metric_definitions")
    metric_code = models.CharField(max_length=80)
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    formula = models.TextField()
    aggregation_method = models.CharField(max_length=20, choices=AggregationMethod.choices)
    source_tables = models.JSONField(default=list)
    supported_granularities = models.JSONField(default=list)
    allowed_dimensions = models.JSONField(default=list, blank=True)
    permission_code = models.CharField(max_length=120, default="analytics.view")
    allow_drill_down = models.BooleanField(default=False)
    contains_sensitive_data = models.BooleanField(default=False)
    missing_data_policy = models.CharField(
        max_length=40,
        choices=MissingDataPolicy.choices,
        default=MissingDataPolicy.MARK_MISSING,
    )
    minimum_quality_rate = models.DecimalField(max_digits=5, decimal_places=4, default=1)
    allows_automated_decision = models.BooleanField(default=False, editable=False)
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = MetricDefinitionQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "metric_code", "-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "metric_code", "version"],
                name="uniq_metric_definition_version",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="metric_definition_version_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(allows_automated_decision=False),
                name="metric_definition_no_auto_decision",
            ),
            models.CheckConstraint(
                condition=models.Q(minimum_quality_rate__gte=0, minimum_quality_rate__lte=1),
                name="metric_definition_quality_rate_range",
            ),
        ]

    def __str__(self):
        return f"{self.tenant_id}:{self.metric_code}:v{self.version}"

    def clean(self):
        existing_versions = type(self).objects.filter(
            tenant_id=self.tenant_id,
            metric_code=self.metric_code,
        )
        if self.pk:
            current = existing_versions.filter(pk=self.pk).values("status").first()
            if (
                current
                and current["status"] != self.status
                and not getattr(self, "_definition_service_write", False)
            ):
                raise ValidationError("Metric definition lifecycle changes require the audited service.")
            return

        if not getattr(self, "_definition_service_write", False):
            raise ValidationError("Metric definitions must be created through the audited service.")
        if not existing_versions.exists() and self.version != 1:
            raise ValidationError("The first metric definition version must be 1.")

    def save(self, *args, **kwargs):
        if self.pk:
            current = type(self).objects.filter(pk=self.pk).values(*self.IMMUTABLE_FIELDS).first()
            if current:
                changed_fields = [field for field in self.IMMUTABLE_FIELDS if current[field] != getattr(self, field)]
                if changed_fields:
                    raise ValidationError(
                        f"Create a new metric definition version instead of updating: {', '.join(sorted(changed_fields))}."
                    )
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._definition_service_write = False


class MetricDataPoint(models.Model):
    class QualityStatus(models.TextChoices):
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        MISSING = "missing", "Missing"
        UNKNOWN = "unknown", "Unknown"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="metric_data_points")
    metric_definition = models.ForeignKey(
        MetricDefinition,
        on_delete=models.PROTECT,
        related_name="data_points",
    )
    source_table = models.CharField(max_length=120)
    source_batch = models.CharField(max_length=120)
    source_record_id = models.CharField(max_length=120)
    calculation_task = models.CharField(max_length=120, blank=True)
    occurred_at = models.DateTimeField()
    dimensions = models.JSONField(default=dict, blank=True)
    numeric_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    quality_status = models.CharField(
        max_length=20,
        choices=QualityStatus.choices,
        default=QualityStatus.UNKNOWN,
    )
    quality_detail = models.JSONField(default=dict, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = SafeMetricDataPointManager()

    class Meta:
        ordering = ["tenant_id", "metric_definition_id", "occurred_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "source_table", "source_record_id", "metric_definition"],
                name="uniq_metric_source_record",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "metric_definition", "occurred_at"], name="idx_metric_point_period"),
            models.Index(fields=["tenant", "quality_status"], name="idx_metric_point_quality"),
        ]

    def clean(self):
        if self.metric_definition_id and self.tenant_id != self.metric_definition.tenant_id:
            raise ValidationError("Metric data point and definition must belong to the same tenant.")
        if self.source_table not in self.metric_definition.source_tables:
            raise ValidationError("Source table is not allowed by the metric definition.")

    def __str__(self):
        return f"{self.tenant_id}:{self.metric_definition.metric_code}:{self.source_record_id}"

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class MetricAggregate(models.Model):
    class Granularity(models.TextChoices):
        DAY = "day", "Day"
        WEEK = "week", "Week"
        MONTH = "month", "Month"

    class QualityStatus(models.TextChoices):
        PASSED = "passed", "Passed"
        DEGRADED = "degraded", "Degraded"
        NO_VALID_DATA = "no_valid_data", "No valid data"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="metric_aggregates")
    metric_definition = models.ForeignKey(
        MetricDefinition,
        on_delete=models.PROTECT,
        related_name="aggregates",
    )
    definition_version = models.PositiveIntegerField()
    granularity = models.CharField(max_length=20, choices=Granularity.choices)
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    dimensions = models.JSONField(default=dict, blank=True)
    dimensions_hash = models.CharField(max_length=64)
    numeric_value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    valid_point_count = models.PositiveIntegerField(default=0)
    excluded_point_count = models.PositiveIntegerField(default=0)
    quality_status = models.CharField(max_length=30, choices=QualityStatus.choices)
    quality_detail = models.JSONField(default=dict)
    is_formal = models.BooleanField(default=False)
    source_lineage = models.JSONField(default=dict)
    refreshed_at = models.DateTimeField()
    calculated_at = models.DateTimeField(auto_now=True)
    objects = MetricAggregateQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "metric_definition_id", "-period_end", "dimensions_hash"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "tenant",
                    "metric_definition",
                    "definition_version",
                    "granularity",
                    "period_start",
                    "period_end",
                    "dimensions_hash",
                ],
                name="uniq_metric_aggregate_slice",
            ),
            models.CheckConstraint(
                condition=models.Q(period_start__lt=models.F("period_end")),
                name="metric_aggregate_valid_period",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_formal=False)
                    | models.Q(quality_status="passed", valid_point_count__gt=0)
                ),
                name="formal_metric_aggregate_has_valid_data",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "metric_definition", "period_end"], name="idx_metric_aggregate_period"),
            models.Index(fields=["tenant", "quality_status"], name="idx_metric_aggregate_quality"),
        ]

    @staticmethod
    def hash_dimensions(dimensions):
        canonical = json.dumps(dimensions or {}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def clean(self):
        if self.metric_definition_id and self.tenant_id != self.metric_definition.tenant_id:
            raise ValidationError("Metric aggregate and definition must belong to the same tenant.")
        if self.metric_definition_id and self.definition_version != self.metric_definition.version:
            raise ValidationError("Aggregate definition version must match its metric definition.")
        if self.is_formal and (
            self.quality_status != self.QualityStatus.PASSED or self.valid_point_count == 0
        ):
            raise ValidationError("Formal aggregates require passed quality and valid data.")

    def save(self, *args, **kwargs):
        if not getattr(self, "_aggregation_service_write", False):
            raise ValidationError("Metric aggregates can only be persisted by the aggregation service.")
        self.dimensions_hash = self.hash_dimensions(self.dimensions)
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._aggregation_service_write = False

    def __str__(self):
        return f"{self.tenant_id}:{self.metric_definition.metric_code}:{self.period_start}"


class MetricAggregateLineageQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Metric lineage is immutable.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Metric lineage is immutable.")


class MetricAggregateLineageManager(models.Manager.from_queryset(MetricAggregateLineageQuerySet)):
    def bulk_create(self, objs, **kwargs):
        seen = set()
        for obj in objs:
            if obj.tenant_id != obj.aggregate.tenant_id:
                raise ValidationError("Metric lineage and aggregate must belong to the same tenant.")
            key = (obj.aggregate_id, obj.source_table, obj.source_batch, obj.calculation_task)
            if key in seen:
                raise ValidationError("Duplicate metric lineage entry in bulk create.")
            seen.add(key)
        return super().bulk_create(objs, **kwargs)

    def bulk_update(self, objs, fields, **kwargs):
        raise ValidationError("Metric lineage is immutable.")


class MetricAggregateLineage(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="metric_aggregate_lineage")
    aggregate = models.ForeignKey(MetricAggregate, on_delete=models.CASCADE, related_name="lineage_records")
    source_table = models.CharField(max_length=120)
    source_batch = models.CharField(max_length=120)
    calculation_task = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = MetricAggregateLineageManager()

    class Meta:
        ordering = ["tenant_id", "aggregate_id", "source_table", "source_batch", "calculation_task"]
        constraints = [
            models.UniqueConstraint(
                fields=["aggregate", "source_table", "source_batch", "calculation_task"],
                name="uniq_metric_aggregate_lineage",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "aggregate"], name="idx_metric_lineage_aggregate"),
            models.Index(fields=["tenant", "source_batch"], name="idx_metric_lineage_batch"),
        ]

    def clean(self):
        if self.aggregate_id and self.tenant_id != self.aggregate.tenant_id:
            raise ValidationError("Metric lineage and aggregate must belong to the same tenant.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.aggregate_id}:{self.source_table}:{self.source_batch}"


class SavedReportView(models.Model):
    """A view shares configuration only; every query rechecks the viewer's scope."""
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="saved_report_views")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="saved_report_views")
    name = models.CharField(max_length=100)
    config = models.JSONField(default=dict)
    is_shared = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [models.Index(fields=["tenant", "owner"], name="idx_saved_report_owner")]

    def clean(self):
        if self.owner_id and self.owner.tenant_id != self.tenant_id:
            raise ValidationError("Report owner must belong to the same tenant.")


class SavedReportViewRevisionQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Saved report view revisions are immutable.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Saved report view revisions are immutable.")

    def delete(self):
        raise ValidationError("Saved report view revisions are immutable.")


class SavedReportViewRevision(models.Model):
    class Action(models.TextChoices):
        BASELINE = "baseline", "迁移登记基线"
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        ARCHIVE = "archive", "Archive"

    view = models.ForeignKey(SavedReportView, on_delete=models.PROTECT, related_name="revisions")
    version = models.PositiveIntegerField()
    config = models.JSONField(default=dict)
    name = models.CharField(max_length=100)
    is_shared = models.BooleanField(default=False)
    action = models.CharField(max_length=20, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="saved_report_view_revisions")
    created_at = models.DateTimeField(auto_now_add=True)
    objects = SavedReportViewRevisionQuerySet.as_manager()

    class Meta:
        ordering = ["version"]
        constraints = [models.UniqueConstraint(fields=["view", "version"], name="uniq_saved_view_revision")]

    def save(self, *args, **kwargs):
        if self.pk or not self._state.adding:
            raise ValidationError("Saved report view revisions are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Saved report view revisions are immutable.")


class ReportExportRequestQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Report exports require the audited export service.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Report exports require the audited export service.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Report exports require the audited export service.")

    def delete(self):
        raise ValidationError("Report export requests are immutable audit roots.")


class ReportExportRequest(models.Model):
    class ReportType(models.TextChoices):
        ANALYTICS_SUMMARY = "analytics_summary", "Analytics summary"
        INVENTORY_ALERTS = "inventory_alerts", "Inventory alerts"
        REPLENISHMENT = "replenishment", "Replenishment recommendations"
        LIFECYCLE = "lifecycle", "Lifecycle reviews"
        BUSINESS_ALERTS = "business_alerts", "Business alerts"
        FINANCE_SUMMARY = "finance_summary", "Finance summary"
        SALES_DETAILS = "sales_details", "Sales details"
        SELF_SERVICE = "self_service", "Self-service report"

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="report_export_requests")
    report_type = models.CharField(max_length=40, choices=ReportType.choices)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="report_export_requests",
    )
    data_scope = models.JSONField(default=list, blank=True)
    source_scope = models.JSONField(default=dict, blank=True)
    filters = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices)
    row_count = models.PositiveIntegerField(default=0)
    masked_file_reference = models.CharField(max_length=240, blank=True)
    file_format = models.CharField(max_length=10, default="csv")
    storage_key = models.CharField(max_length=255, blank=True)
    storage_alias = models.CharField(max_length=64, blank=True)
    file_size = models.PositiveBigIntegerField(null=True, blank=True)
    content_type = models.CharField(max_length=80, blank=True)
    file_sha256 = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=200, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    objects = ReportExportRequestQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "-requested_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "requested_by", "status"], name="idx_report_export_owner"),
            models.Index(fields=["tenant", "report_type", "requested_at"], name="idx_report_export_type"),
        ]

    def clean(self):
        if self.requested_by_id and self.requested_by.tenant_id != self.tenant_id:
            raise ValidationError("Report export requester must belong to the same tenant.")
        if self.masked_file_reference and not self.masked_file_reference.startswith(("placeholder://", "export://")):
            raise ValidationError("Export reference scheme is not allowed.")
        if self.file_format not in {"csv", "txt", "zip"}:
            raise ValidationError("Export format must be csv, txt or zip.")
        if self.storage_key and (self.storage_key.startswith(("/", "\\")) or ".." in self.storage_key.split("/")):
            raise ValidationError("Export storage key must be a safe relative path.")

    def save(self, *args, **kwargs):
        if not getattr(self, "_export_service_write", False):
            raise ValidationError("Report exports require the audited export service.")
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._export_service_write = False

    def delete(self, *args, **kwargs):
        raise ValidationError("Report export requests are immutable audit roots.")


class ReportExportAuditLogQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Report export audit logs are immutable.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Report export audit logs are immutable.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Report export audit logs require the export service.")

    def delete(self):
        raise ValidationError("Report export audit logs are immutable.")


class ReportExportAuditLog(models.Model):
    class Action(models.TextChoices):
        REQUEST = "request", "Request"
        VIEW = "view", "View"
        DOWNLOAD = "download", "Download"

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="report_export_audit_logs")
    export_request = models.ForeignKey(ReportExportRequest, on_delete=models.PROTECT, related_name="audit_logs")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="report_export_audit_logs")
    action = models.CharField(max_length=20, choices=Action.choices)
    result = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ReportExportAuditLogQuerySet.as_manager()

    class Meta:
        ordering = ["tenant_id", "export_request_id", "created_at", "id"]
        indexes = [models.Index(fields=["tenant", "export_request", "action"], name="idx_report_export_audit")]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValidationError("Report export audit logs are immutable.")
        if not getattr(self, "_export_service_write", False):
            raise ValidationError("Report export audit logs require the export service.")
        kwargs["force_insert"] = True
        self.full_clean()
        try:
            super().save(*args, **kwargs)
        finally:
            self._export_service_write = False

    def delete(self, *args, **kwargs):
        raise ValidationError("Report export audit logs are immutable.")
