"""Read attributed SKU facts within the intersection of archive and BD scopes."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import F
from django.db.models.functions import Lower, Trim
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.audit.services import write_operation_log
from apps.masterdata.models import StoreMaster

from .attribution import _bd_reporting_scope, rule_version_for
from .models import AffiliateOrderSnapshot, BdOrderAttributionSnapshot, CreatorProductStyle, SampleFulfillment
from .scopes import filter_queryset
from .settlement import NO_REFUND_MARKERS, SETTLED


MARKETS = ("PH", "MY", "TH")
BEIJING = ZoneInfo("Asia/Shanghai")


def _orders(user, creator, *, editing=False):
    tenant = user.tenant
    stores = StoreMaster.objects.filter(tenant=tenant, country_code__in=MARKETS)
    stores = filter_queryset(user, stores, "influencers.view")
    if editing:
        stores = filter_queryset(user, stores, "influencers.manage")
    store_ids, samples = _bd_reporting_scope(user, tenant)
    links = BdOrderAttributionSnapshot.objects.filter(
        tenant=tenant, influencer=creator, rule="strict", rule_version=rule_version_for("strict"),
        # Skip rows corrected by ingestion until the matching attribution is refreshed.
        order_snapshot__order_id=F("order_id"), order_snapshot__sku_id=F("sku_id"),
        order_snapshot__product_id=F("product_id"), order_snapshot__store_id=F("store_id"),
        sample_attribution__store_id=F("store_id"), sample_attribution__fulfillment__store_id=F("store_id"),
        sample_attribution__tenant=tenant, sample_attribution__influencer=creator,
        sample_attribution__fulfillment__tenant=tenant, sample_attribution__fulfillment__influencer=creator,
        sample_attribution__fulfillment__is_deleted=False,
    ).exclude(sample_attribution__fulfillment__status=SampleFulfillment.Status.CANCELLED)
    if store_ids is not None:
        stores = stores.filter(pk__in=store_ids)
        links = links.filter(sample_attribution_id__in=samples.values("pk"))
    return AffiliateOrderSnapshot.objects.filter(
        tenant=tenant, pk__in=links.values("order_snapshot_id"), store_id__in=stores.values("pk"),
    ).alias(refund=Lower(Trim("fully_returned")), settlement=Trim("settlement_status")).filter(
        settlement=SETTLED, refund__in=NO_REFUND_MARKERS,
    )


class Period(serializers.Serializer):
    start_date = serializers.DateField()
    end_date = serializers.DateField()

    def validate(self, attrs):
        start, end = attrs["start_date"], attrs["end_date"]
        if end >= timezone.localdate(timezone=BEIJING) or not 0 <= (end - start).days <= 30:
            raise ValidationError("请选择截至昨日的 1 至 31 天。")
        return attrs


def market_sales(user, creator, params):
    yesterday = timezone.localdate(timezone=BEIJING) - timedelta(days=1)
    period = Period(data={
        "start_date": params.get("start_date", (yesterday - timedelta(days=6)).isoformat()),
        "end_date": params.get("end_date", yesterday.isoformat()),
    })
    period.is_valid(raise_exception=True)
    start = datetime.combine(period.validated_data["start_date"], time.min, tzinfo=BEIJING)
    end = datetime.combine(period.validated_data["end_date"] + timedelta(days=1), time.min, tzinfo=BEIJING)
    facts = _orders(user, creator).filter(data_time__gte=start, data_time__lt=end).order_by(
        "source", "shop_abbr", "site", "order_id", "sku_id", "pk",
    ).values("store_id", "store__code", "store__country_code", "shop_abbr", "site", "order_id", "sku_id",
             "product_id", "product_name", "currency", "quantity", "estimated_commission_base")
    seen, products = set(), {}
    for row in facts.iterator(chunk_size=1000):
        # Same business key as BD performance, including legacy duplicate imports.
        key = tuple(row[field].strip().casefold() for field in ("shop_abbr", "site", "order_id", "sku_id"))
        if key in seen:
            continue
        seen.add(key)
        group = (row["store_id"], row["product_id"], row["currency"])
        product = products.setdefault(group, {
            "market": row["store__country_code"], "store_id": row["store_id"], "store": row["store__code"],
            "product_id": row["product_id"], "name": row["product_name"], "currency": row["currency"],
            "quantity": 0, "gmv": Decimal(0),
        })
        product["quantity"] += row["quantity"]
        amount = row["estimated_commission_base"]
        if amount is None:
            product["gmv"] = None
        elif product["gmv"] is not None:
            product["gmv"] += amount

    styles = {(s.store_id, s.product_id): s for s in CreatorProductStyle.objects.filter(
        tenant=user.tenant, influencer=creator, store_id__in={k[0] for k in products},
    )}
    for (store_id, product_id, _), row in products.items():
        style = styles.get((store_id, product_id))
        row.update(style=style.style if style else "", version=style.version if style else 0)
        if row["gmv"] is not None:
            row["gmv"] = format(row["gmv"], "f")
    return {**period.data, "products": list(products.values())}


class StyleInput(serializers.Serializer):
    store_id = serializers.IntegerField(min_value=1)
    product_id = serializers.CharField(max_length=160)
    style = serializers.CharField(max_length=120, allow_blank=True)
    version = serializers.IntegerField(min_value=0)


def save_style(user, creator, data):
    form = StyleInput(data=data)
    form.is_valid(raise_exception=True)
    fields = form.validated_data.copy()
    text, version = fields.pop("style"), fields.pop("version")
    if not _orders(user, creator, editing=True).filter(**fields).exists():
        raise ValidationError("无可编辑的出单记录。")
    # The view locks the parent even for the first edit, before a style row exists.
    row, created = CreatorProductStyle.objects.select_for_update().get_or_create(
        tenant=user.tenant, influencer=creator, **fields, defaults={"style": text},
    )
    if version != (0 if created else row.version):
        raise ValidationError("视频风格已更新，请刷新后重试。")
    if not created:
        row.style = text
        row.version += 1
        row.save(update_fields=["style", "version"])
    write_operation_log(tenant=user.tenant, user=user, module="influencers", action="update",
                        object_type="creator_product_style", object_id=row.pk,
                        before_data={"version": version}, after_data={"version": row.version, "influencer": creator.pk})
    return {"style": row.style, "version": row.version}
