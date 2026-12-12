import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import JSONObject


READ_SOURCES = ("sync", "preview_read", "quick_check")


def public_attempt_target():
    # Project sync progress in SQL; polling must not load multi-page checkpoints.
    fields = ("op", "scope", "started_at", "activities", "items", "unavailable_activities", "validation", "sync_slices")
    return models.Case(models.When(batch__source__in=READ_SOURCES, then=JSONObject(**{k: models.F("target__" + k) for k in fields})),
                       default=models.F("target"), output_field=models.JSONField())


class Activity(models.Model):
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT, related_name="+")
    platform = models.CharField(max_length=12)
    external_id = models.CharField(max_length=120)
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=32, default="FIXED_PRICE")
    product_level = models.CharField(max_length=16, default="VARIATION")
    status = models.CharField(max_length=24)
    start = models.BigIntegerField(null=True)
    end = models.BigIntegerField(null=True)
    revision = models.CharField(max_length=64)
    items_available = models.BooleanField(default=True)
    generation = models.UUIDField()
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["store", "external_id"], name="discount_activity_identity")]
        indexes = [models.Index(fields=["tenant", "platform", "store", "status"], name="discount_activity_scope")]


class Item(models.Model):
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="items")
    product_id = models.CharField(max_length=120)
    sku_id = models.CharField(max_length=120)
    seller_sku = models.CharField(max_length=255)
    spu = models.CharField(max_length=255, blank=True)
    spec1 = models.CharField(max_length=255, blank=True)
    spec2 = models.CharField(max_length=255, blank=True)
    original_price = models.DecimalField(max_digits=20, decimal_places=6, null=True)
    price = models.DecimalField(max_digits=20, decimal_places=6, null=True)
    discount = models.DecimalField(max_digits=10, decimal_places=4, null=True)
    purchase_limit = models.IntegerField(null=True)
    start = models.CharField(max_length=40, blank=True)
    end = models.CharField(max_length=40, blank=True)
    promotion_status = models.CharField(max_length=16, default="configured")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["activity", "product_id", "sku_id"], name="discount_item_identity")]
        indexes = [models.Index(fields=["activity", "seller_sku"], name="discount_item_lookup"),
                   models.Index(fields=["activity", "spu"], name="discount_item_spu")]


class Preview(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    platform = models.CharField(max_length=12)
    source = models.CharField(max_length=16)
    request = models.JSONField()
    targets = models.JSONField()
    fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()


class Batch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    platform = models.CharField(max_length=12)
    source = models.CharField(max_length=16)
    preview = models.OneToOneField(Preview, on_delete=models.PROTECT, null=True, related_name="+")
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, related_name="+")
    request_id = models.UUIDField()
    status = models.CharField(max_length=24, default="queued")
    message = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "request_id"], name="discount_request_identity")]
        indexes = [models.Index(fields=["tenant", "platform", "-created_at"], name="discount_batch_scope")]


class Attempt(models.Model):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="attempts")
    store = models.ForeignKey("masterdata.StoreMaster", on_delete=models.PROTECT, related_name="+")
    target = models.JSONField()
    status = models.CharField(max_length=24, default="queued")
    message = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["batch", "status", "id"], name="discount_attempt_page")]


class StoreLease(models.Model):
    store = models.OneToOneField("masterdata.StoreMaster", primary_key=True, on_delete=models.PROTECT, related_name="+")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, null=True, related_name="+")
    # A crashed write is never automatically reclaimed and sent again.
    claimed_at = models.DateTimeField(null=True)


class AppPacer(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    next_at = models.DateTimeField()
