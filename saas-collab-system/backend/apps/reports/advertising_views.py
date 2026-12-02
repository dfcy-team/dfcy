from contextlib import nullcontext

from django.db import connections
from django.db.models import Exists, F, OuterRef, Q
from rest_framework.exceptions import PermissionDenied
from apps.common.module_gate import is_module_enabled
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError

from apps.common.responses import paginated_data, success_response
from apps.integrations.models import ShopeeAdvertisingRecord
from apps.integrations.shopee_advertising import DATASETS
from apps.masterdata.models import StoreMaster
from .permissions import IsAdvertisingViewer
from .advertising_dataset import filter_advertising_dimensions, apply_advertising_scopes


class AdvertisingQuerySerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=DATASETS, default="shop_daily")
    store_id = serializers.IntegerField(min_value=1, required=False)
    store_ids = serializers.CharField(max_length=2400, required=False)
    currency = serializers.CharField(max_length=12, required=False)
    region = serializers.CharField(max_length=12, required=False)
    country = serializers.CharField(max_length=12, required=False)
    storecountry = serializers.CharField(max_length=12, required=False)
    platform = serializers.ChoiceField(choices=["shopee", "lazada"], required=False)
    platforms = serializers.CharField(max_length=240, required=False)
    period_start = serializers.DateField(required=False)
    period_end = serializers.DateField(required=False)
    page = serializers.IntegerField(min_value=1, default=1)
    page_size = serializers.IntegerField(min_value=1, max_value=100, default=20)


class AdvertisingRecordSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source="store.name", read_only=True)
    source_run_id = serializers.CharField(source="source_run.run_id", read_only=True)

    class Meta:
        model = ShopeeAdvertisingRecord
        fields = ["id", "store_id", "store_name", "kind", "report_date", "campaign_id",
                  "currency", "report_timezone", "data", "source_run_id", "updated_at"]


def _prefer_shopee_ads_order_index(execute, sql, params, many, context):
    # MySQL can drive this query from stores and scan all their facts before
    # filtering by kind. Drive campaign pagination from the matching fact index.
    table = ShopeeAdvertisingRecord._meta.db_table
    if sql.startswith("SELECT ") and sql.partition(" FROM ")[2].startswith(f"`{table}` "):
        hint = f"/*+ JOIN_PREFIX({table}) INDEX({table} idx_shopee_ads_order) */ "
        sql = "SELECT " + hint + sql[len("SELECT "):]
    return execute(sql, params, many, context)


@api_view(["GET"])
@permission_classes([IsAdvertisingViewer])
def advertising_records(request):
    if not is_module_enabled("marketing"):
        raise PermissionDenied("营销管理模块当前已关闭。")
    if set(request.query_params) - set(AdvertisingQuerySerializer().fields):
        raise ValidationError("Unknown advertising query parameter.")
    query = AdvertisingQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    values = query.validated_data
    if values.get("period_start") and values.get("period_end") and values["period_start"] > values["period_end"]:
        raise ValidationError("开始日期不能晚于结束日期。")
    if values.get("platform") == "lazada":
        from .lazada_advertising import daily_spend_report
        return success_response(daily_spend_report(request, values))
    queryset = apply_advertising_scopes(
        request.user, ShopeeAdvertisingRecord.objects.filter(tenant=request.user.tenant),
    )
    scoped_store_records = queryset.filter(store_id=OuterRef("pk"))
    stores = list(
        StoreMaster._base_manager.filter(Exists(scoped_store_records))
        .order_by("pk")
        .values(store_id=F("pk"), **{"store__name": F("name")})
    )
    queryset = queryset.filter(kind=values["kind"]).select_related("store", "source_run")
    queryset = filter_advertising_dimensions(queryset, values)
    if values["kind"] in {"shop_daily", "shop_hourly", "campaign_daily", "campaign_hourly"}:
        if values.get("period_start"):
            queryset = queryset.filter(report_date__gte=values["period_start"])
        if values.get("period_end"):
            queryset = queryset.filter(report_date__lte=values["period_end"])
    elif values["kind"] in {"gms_campaign", "gms_item"}:
        # Return daily facts plus exact legacy aggregates; the UI selects one coverage per campaign.
        exact, daily = Q(), Q(data__period_start=F("data__period_end"))
        if values.get("period_start"):
            start = values["period_start"].isoformat()
            exact &= Q(data__period_start=start)
            daily &= Q(data__period_start__gte=start)
        if values.get("period_end"):
            end = values["period_end"].isoformat()
            exact &= Q(data__period_end=end)
            daily &= Q(data__period_end__lte=end)
        if values.get("period_start") or values.get("period_end"):
            queryset = queryset.filter(exact | daily) if values["kind"] == "gms_campaign" else queryset.filter(exact)
    connection = connections[queryset.db]
    query_context = nullcontext()
    if values["kind"] in {"campaign_daily", "campaign_hourly"} and connection.vendor == "mysql":
        query_context = connection.execute_wrapper(_prefer_shopee_ads_order_index)
    with query_context:
        result = paginated_data(
            request, queryset.order_by("-report_date", "-updated_at", "-id"),
            AdvertisingRecordSerializer, page=values["page"], page_size=values["page_size"],
        )
    result.update({"stores": stores, "platform": "shopee", "attribution_days": 7,
                   "notice": "广告报表消耗不等于账单扣费；直接和广泛归因不可相加，店铺与活动日报不可重复汇总。"})
    return success_response(result)
