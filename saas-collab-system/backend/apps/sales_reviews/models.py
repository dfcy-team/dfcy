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
    posted = models.DateTimeField()
    replied = models.BooleanField(null=True)
    response = models.TextField(blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("store", "platform", "shop", "external_id"), name="sales_review_identity"
        )]
        indexes = [models.Index(fields=("store", "posted"), name="sales_review_date")]


class ReviewReply(models.Model):
    review = models.OneToOneField(ProductReview, on_delete=models.PROTECT, related_name="attempt")
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    automatic = models.BooleanField(default=False)
    content = models.TextField()
    status = models.CharField(max_length=20, default="pending")
    created = models.DateTimeField(auto_now_add=True)
