"""Read persisted SMAX facts. GET never calls Lazada or refreshes a token."""
from django.db.models import Count, F, Max, Min, Sum
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.common.responses import paginated_data
from apps.integrations.lazada_advertising import _money
from apps.integrations.lazada_api_service import scoped_authorizations
from apps.integrations.models import LazadaAdvertisingDailySpend, LazadaApiSnapshot
from apps.permissions.ui_p6_scopes import analytics_dimensions_allowed, filter_analytics_queryset


class DailySpendSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source="store.name", read_only=True)
    store_code = serializers.CharField(source="store.code", read_only=True)

    class Meta:
        model = LazadaAdvertisingDailySpend
        fields = ["id", "store_id", "store_name", "store_code", "report_date", "currency", "spend",
                  "report_timezone", "source_snapshot_id", "overview_snapshot_id", "updated_at"]


def daily_spend_report(request, values):
    if values["kind"] != "shop_daily" or not values.get("period_start") or not values.get("period_end"):
        raise ValidationError("Lazada 仅支持店铺日报，必须选择开始和结束日期。")
    start, end = values["period_start"], values["period_end"]
    if not 0 <= (end - start).days < 31:
        raise ValidationError("Lazada 广告日报每次查询连续 1～31 天。")
    if set(values) & {"store_ids", "platforms", "country", "storecountry", "region"}:
        raise ValidationError("Lazada 请使用店铺、币种和日期筛选。")
    scoped = filter_analytics_queryset(request.user, LazadaAdvertisingDailySpend.objects.filter(
        tenant=request.user.tenant, store__tenant=request.user.tenant, store__platform__platform_type="lazada",
        source_snapshot__tenant=request.user.tenant, source_snapshot__authorization__tenant=request.user.tenant,
        source_snapshot__authorization__store_id=F("store_id"),
        overview_snapshot__tenant=request.user.tenant, overview_snapshot__authorization_id=F("source_snapshot__authorization_id"),
    ), "analytics.view")
    stores = {row["store_id"]: row for row in scoped.order_by("store_id").values("store_id", "store__name", "store__code").distinct()}
    # Sync targets require their own integration scopes, not just analytics access.
    try:
        authorizations = scoped_authorizations(request.user, execute=True).filter(status="active")
        for auth in authorizations:
            dimensions = {"platform": "lazada", "store_id": auth.store_id, "country": auth.region.upper()}
            if analytics_dimensions_allowed(request.user, "analytics.view", dimensions):
                stores[auth.store_id] = {"store_id": auth.store_id, "store__name": auth.store.name,
                    "store__code": auth.store.code, "authorization_id": auth.pk}
    except PermissionDenied:
        pass
    rows = scoped.filter(report_date__range=(start, end))
    if values.get("store_id"):
        rows = rows.filter(store_id=values["store_id"])
    if values.get("currency"):
        rows = rows.filter(currency=values["currency"])
    summaries = []
    groups = list(rows.values("store_id", "store__name", "store__code", "currency", "report_timezone").annotate(
        spend=Sum("spend"), days=Count("id"), overview_min=Min("overview_snapshot_id"), overview_max=Max("overview_snapshot_id")))
    sources = LazadaApiSnapshot.objects.filter(tenant=request.user.tenant).in_bulk(
        {group["overview_min"] for group in groups if group["overview_min"] == group["overview_max"]})
    for group in groups:
        complete = group["days"] == (end - start).days + 1
        metrics = {}
        if complete and group["overview_min"] == group["overview_max"]:
            source = sources[group["overview_min"]]
            if source.parameters.get("startDate") == str(start) and source.parameters.get("endDate") == str(end):
                detail = source.response.get("result", {}).get("reportOverviewDetailDTO", {})
                for key in ("spend", "revenue", "clicks", "impressions", "unitsSold", "roi", "ctr", "cpc"):
                    if key in detail:
                        try:
                            metrics[key] = str(_money(detail[key]))
                        except ValidationError:
                            pass  # Missing/malformed optional metrics stay absent, not zero.
        summaries.append({key: value for key, value in group.items() if key not in {"overview_min", "overview_max"}} |
                         {"spend": format(group["spend"], ".4f"), "complete": complete, "expected_days": (end - start).days + 1,
                          "overview_metrics": metrics})
    result = paginated_data(request, rows.select_related("store").order_by("-report_date", "store_id"),
                            DailySpendSerializer, page=values["page"], page_size=values["page_size"])
    return {**result, "platform": "lazada", "solution": "Sponsored Max", "stores": list(stores.values()),
            "summaries": summaries, "notice": "报表花费不等于账单扣费；不同币种不合并，缺失日期不视为零。期间收入为 API revenue 字段，未认定等于后台 Guided GMV。"}


def analysis_report(request, store_id):
    from apps.integrations.lazada_api_models import LazadaAdsState, LazadaAdsPeriod
    from django.utils import timezone
    from zoneinfo import ZoneInfo
    from apps.masterdata.models import StoreMaster

    user = request.user
    from apps.integrations.lazada_api_service import MarketplaceStoreAuthorization
    from apps.reports.advertising_dataset import filter_advertising_stores
    from django.db.models import Q

    active = MarketplaceStoreAuthorization.objects.filter(
        tenant=user.tenant, platform="lazada", region="PH", status="active"
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    shops = filter_advertising_stores(user, StoreMaster.objects.filter(
        platform__platform_type="lazada", country_code="PH", currency="PHP",
        pk__in=active.values("store_id")))
    stores = list(shops.order_by("pk").values("id", "name"))
    if store_id is None:
        ready = set(LazadaAdsState.objects.filter(tenant=user.tenant, store_id__in=[s["id"] for s in stores])
                    .exclude(published={}).values_list("store_id", flat=True))
        return {"stores": sorted(stores, key=lambda s: s["id"] not in ready)}
    if store_id not in {s["id"] for s in stores}:
        raise PermissionDenied("当前店铺不在可见范围。")
    state = LazadaAdsState.objects.filter(tenant=user.tenant, store_id=store_id,
        authorization__in=active.filter(store_id=store_id)).first()
    report = state.published if state else None
    if report and report.get("stores") and report.get("days"):
        shop = report["stores"][0]
        periods = LazadaAdsPeriod.objects.filter(state=state)
        if shop.get("campaigns") and shop["id"] == store_id:
            campaign = shop["campaigns"][0]["campaignId"]
            end = report["today"] if shop["order"].get("today") else report["days"][-1]
            saved = periods.filter(kind="items", start__gte=report["days"][0], end__lte=end)
            for start, finish, item in saved.values_list("start", "end", "data"):
                if item.get("campaignId") == campaign and isinstance(item.get("rows"), list):
                    shop["exposed"].setdefault(f"{start}/{finish}", item)
        history = periods.filter(kind="smax_history", start__gte=report["days"][0], end__lte=report["days"][-1])
        for day, data in history.values_list("start", "data"):
            key = day.isoformat()
            if key in report["days"]:
                idx = report["days"].index(key)
                if all(shop["order"]["series"][k][idx] == data["totals"][k] for k in ("spend", "revenue")):
                    shop.setdefault("history", {})[key] = data
        _add_hourly_snapshots(state, report["days"], shop)
        stamp = periods.filter(kind="daily", start=report["days"][-1]).values_list("updated_at", flat=True).first()
        active = state.locked_until and state.locked_until > timezone.now()
        report["sync"] = {
            "status": "同步中" if active else "上次同步失败，显示已存数据" if state.last_error else
                      "定时同步已开启" if state.enabled else "定时同步未开启",
            "daily": stamp.astimezone(ZoneInfo("Asia/Manila")).strftime("%Y/%m/%d %H:%M") if stamp else None,
        }
    return {"report": report, "scheduled": bool(state and state.enabled),
            "warning": state.last_error if state else ""}


def _add_hourly_snapshots(state, days, shop):
    """Show raw hour points separately. Never replace verified periods or daily totals."""
    from decimal import Decimal, InvalidOperation
    from apps.integrations.lazada_ads_sync import number, ratio, ZONE

    if not shop.get("order", {}).get("series"):
        return
    pending = {key: i for i, key in enumerate(days) if key not in shop.get("history", {})}
    rows = LazadaApiSnapshot.objects.filter(
        tenant_id=state.tenant_id, authorization_id=state.authorization_id,
        operation="smax_ad_metrics", status="succeeded", parameters__useRtTable=True,
        parameters__attributionType=2, parameters__metricType__in=[1, 6],
        parameters__startDate__gte=days[0], parameters__startDate__lte=days[-1],
    ).order_by("-pk").values_list("parameters", "response", "created_at")
    pairs = {}
    for params, response, stamp in rows:
        key = params["startDate"]
        if key not in pending or params["endDate"] != key:
            continue
        field = "spend" if params["metricType"] == 1 else "revenue"
        result = response.get("result") or {}
        values = result.get("metricList") or []
        hours = result.get("hourList") or []
        if not hours or len(hours) != len(values) or hours != list(map(str, range(len(hours)))) or len(hours) > 24:
            continue
        try:
            points = [number(v) if v is not None else None for v in values]
        except (InvalidOperation, ValidationError):
            continue
        total = shop["order"]["series"][field][pending[key]]
        if not any(v is not None for v in points) or (total and not any(points) and len(points) == 24):
            continue
        pair = pairs.setdefault(key, {})
        if field not in pair or len(points) > len(pair[field][0]):
            pair[field] = (points, stamp)
    for key, pair in pairs.items():
        series = {k: v[0] + [None] * (24 - len(v[0])) for k, v in pair.items()}
        for field in ("spend", "revenue"):
            series.setdefault(field, [None] * 24)
        series["roi"] = [ratio(a, b) if a is not None and b else None
                         for a, b in zip(series["revenue"], series["spend"])]
        item = {"series": series, "time": max(v[1] for v in pair.values()).astimezone(ZONE).strftime("%Y/%m/%d %H:%M")}
        totals = {k: shop["order"]["series"][k][pending[key]] for k in ("spend", "revenue")}
        if any(None in series[k] or totals[k] is None for k in totals):
            shop.setdefault("partialHours", {})[key] = item
            continue
        delta = {k: float(Decimal(str(series[k][-1])) - Decimal(str(totals[k]))) for k in totals}
        if any(delta.values()):
            item["delta"] = delta
            shop.setdefault("hourlyDifferences", {})[key] = item
        else:
            shop.setdefault("history", {})[key] = item
