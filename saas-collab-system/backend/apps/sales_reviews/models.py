from django.conf import settings
from django.db import models


class ReviewSettings(models.Model):
    store = models.OneToOneField("masterdata.StoreMaster", on_delete=models.PROTECT)
    editor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    scheduled = models.BooleanField(default=False)
    auto_enabled = models.BooleanField(default=False)
    enabled_since = models.DateTimeField(null=True)
    templates = models.JSONField(default=list)
    rules = models.JSONField(default=list)
    last_sync = models.DateTimeField(null=True)
    status = models.CharField(max_length=80, blank=True)
    updated = models.DateTimeField(auto_now=True)


class ProductReview(models.Model):
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT)
    platform = models.CharField(max_length=20)
    shop = models.CharField(max_length=120)
    external_id = models.CharField(max_length=191)
    product = models.CharField(max_length=240)
    sku = models.CharField(max_length=191, blank=True)
    stars = models.PositiveSmallIntegerField()
    text = models.TextField(blank=True)
    images = models.JSONField(default=list)
    videos = models.JSONField(null=True, editable=False)
    posted = models.DateTimeField()
    # Delimit whole labels so each corrected topic is filterable on SQLite and MySQL.
    corrected_topics = models.TextField(null=True, editable=False)
    order_ref = models.CharField(max_length=191, null=True, editable=False)
    first_seen_at = models.DateTimeField(null=True, editable=False)
    removed_at = models.DateTimeField(null=True, editable=False)
    imported_history = models.BooleanField(null=True, editable=False)
    replied = models.BooleanField(null=True)
    reply_restricted = models.BooleanField(null=True, editable=False)
    response = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("store", "platform", "shop", "external_id"), name="sales_review_identity"
        )]
        indexes = [models.Index(fields=("store", "posted"), name="sales_review_date")]


class ReviewMapping(models.Model):
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT)
    product = models.CharField(max_length=240)
    sku = models.CharField(max_length=191)
    internal = models.ForeignKey("products.ProductSKU", null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("store", "product", "sku"), name="review_mapping_scope")]


class ReviewReply(models.Model):
    review = models.OneToOneField(ProductReview, on_delete=models.PROTECT, related_name="attempt")
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    automatic = models.BooleanField(default=False)
    content = models.TextField()
    status = models.CharField(max_length=20, default="pending")
    created = models.DateTimeField(auto_now_add=True)


class ReviewDefaults(models.Model):
    delivery = models.JSONField(default=dict, editable=False)
    tenant = models.OneToOneField("tenants.Tenant", on_delete=models.PROTECT)
    sections = models.JSONField(default=dict)
    version = models.PositiveIntegerField(default=0)
    editor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)


class ReviewPolicy(models.Model):
    delivery = models.JSONField(default=dict, editable=False)
    overrides = models.JSONField(null=True, editable=False)
    store = models.OneToOneField("masterdata.StoreMaster", on_delete=models.PROTECT)
    alerts = models.JSONField(default=dict)
    interval = models.PositiveSmallIntegerField(default=1)
    sync_minutes = models.PositiveSmallIntegerField(null=True)
    product_checked_at = models.DateTimeField(null=True, editable=False)
    hour = models.PositiveSmallIntegerField(default=0)
    editor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField(default=0)
    updated = models.DateTimeField(auto_now=True)


class ReviewCase(models.Model):
    review = models.OneToOneField(ProductReview, on_delete=models.PROTECT, related_name="issue")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    level = models.PositiveSmallIntegerField()
    reasons = models.JSONField(default=list)
    snapshot = models.JSONField()
    state = models.CharField(max_length=16, default="unassigned")
    found = models.DateTimeField(auto_now_add=True)
    started = models.DateTimeField()
    due = models.DateTimeField()
    warning = models.DateTimeField(null=True)
    needs_after = models.BooleanField(null=True, editable=False)
    exchange = models.ForeignKey("sales_management.OrderRegistration", null=True, on_delete=models.PROTECT)
    aftersales = models.ForeignKey("sales_management.AftersalesCase", null=True, on_delete=models.PROTECT)
    escalation_at = models.DateTimeField(null=True, editable=False)

    def save(self, *args, **kwargs):
        from .alerts import warning_at
        from datetime import timedelta
        from .worktime import advance
        self.warning = warning_at(self)
        self.escalation_at = advance(self.due, timedelta(hours=self.snapshot.get("escalation_hours", 24)), self.snapshot.get("calendar"))
        super().save(*args, **kwargs)

    next_check = models.DateTimeField(null=True, db_index=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT,
                                    related_name="resolved_reviews")
    resolved = models.DateTimeField(null=True)
    historical = models.BooleanField(default=False)
    cycle = models.PositiveIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [models.Index(fields=["state", "due"], name="reviews_state_due"),
                   models.Index(fields=["owner", "state"], name="reviews_owner_state")]


class ReviewEvent(models.Model):
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT)
    review = models.ForeignKey(ProductReview, on_delete=models.PROTECT, null=True, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    kind = models.CharField(max_length=24)
    action = models.CharField(max_length=60)
    status = models.CharField(max_length=24)
    created = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)
    cycle = models.PositiveIntegerField(default=0)
    data = models.JSONField(default=dict)
    unique_key = models.CharField(max_length=191, null=True, unique=True)

    class Meta:
        indexes = [models.Index(fields=["store", "kind", "created"], name="reviews_log_store_kind"),
                   models.Index(fields=["review", "cycle", "action"], name="reviews_case_action")]


class ReviewTranslation(models.Model):
    review = models.OneToOneField(ProductReview, on_delete=models.CASCADE, related_name="translation")
    source_digest = models.CharField(max_length=64)
    chinese = models.TextField(blank=True)
    failed = models.BooleanField(default=False)
