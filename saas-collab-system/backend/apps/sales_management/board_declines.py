"""On-demand, bounded product decline ranking for the sales board."""
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, F, FloatField, Max, Q, Sum
from django.db.models.functions import Cast
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.commerce.models import SalesOrder, SalesOrderItem
from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import check_user_permission
from apps.sales_management.reporting import _local_day_expression
from apps.sales_management.scopes import filter_sales_queryset
from apps.sales_management.views import _decimal_string


MAX_DAYS = 31
MAX_STORE_ID = 9_223_372_036_854_775_807


def _params(request):
    allowed = {"date_from", "date_to", "platform", "region", "store_id", "store_ids", "currency", "metric", "evidence_product", "source_currency"}
    if set(request.query_params) - allowed or any(
        len(request.query_params.getlist(key)) != 1 for key in request.query_params
    ):
        raise ValidationError({"filters": "仅支持日期、平台、地区、店铺、币种和排行指标筛选，每项只能提供一次。"})
    yesterday = timezone.localdate(timezone=ZoneInfo(settings.SUPPLY_CHAIN_TIME_ZONE)) - timedelta(days=1)
    try:
        end = date.fromisoformat(request.query_params.get("date_to") or yesterday.isoformat())
        start = date.fromisoformat(request.query_params.get("date_from") or end.isoformat())
    except (TypeError, ValueError) as exc:
        raise ValidationError({"date_from": "日期必须使用 YYYY-MM-DD 格式。"}) from exc
    if start == end == yesterday + timedelta(days=1):
        start = end = yesterday
    if start < date(1970, 1, 2):
        raise ValidationError({"date_from": "日期超出可查询范围。"})
    if start > end:
        raise ValidationError({"date_to": "结束日期不能早于开始日期。"})
    if end > timezone.now().astimezone(UTC).date() + timedelta(days=1):
        raise ValidationError({"date_to": "结束日期超出允许查询范围。"})
    days = (end - start).days + 1
    if days > MAX_DAYS:
        raise ValidationError({"date_to": f"日期范围最多 {MAX_DAYS} 天。"})

    from .realtime_board import validate_board_store_ids
    store_ids = validate_board_store_ids(request.query_params)
    store_id = request.query_params.get("store_id", "")
    if store_id and (
        not store_id.isascii() or not store_id.isdecimal() or len(store_id) > 19
        or not 1 <= int(store_id) <= MAX_STORE_ID
    ):
        raise ValidationError({"store_id": "store_id 必须为正整数。"})
    currency = request.query_params.get("currency", "CNY").strip().upper()
    if not currency or not currency.isascii() or not currency.isalnum() or len(currency) > 8:
        raise ValidationError({"currency": "必须指定有效币种代码。"})
    metric = request.query_params.get("metric", "amount")
    if metric not in {"amount", "percent"}:
        raise ValidationError({"metric": "metric 仅支持 amount 或 percent。"})
    platform = request.query_params.get("platform", "").strip().lower()
    region = request.query_params.get("region", "").strip().upper()
    if region and (len(region) not in {2, 3} or not region.isascii() or not region.isalpha()):
        raise ValidationError({"region": "国家代码必须为 2 或 3 个英文字母。"})
    product = request.query_params.get("evidence_product", "").strip()
    source = request.query_params.get("source_currency", "").strip().upper()
    if (product or source) and not (product and store_id and source and len(product) <= 255 and len(source) <= 8):
        raise ValidationError({"evidence_product": "查看依据需要指定店铺、原币和平台商品。"})
    previous_to = start - timedelta(days=1)
    previous_from = start - timedelta(days=days)
    return {
        "date_from": start, "date_to": end, "previous_from": previous_from,
        "previous_to": previous_to, "days": days, "platform": platform or None,
        "region": region or None, "store_ids": store_ids, "store_id": int(store_id) if store_id else None,
        "currency": currency, "metric": metric, "product": product, "source": source,
    }


def _diagnosis(current, previous, order_count):
    return {
        "status": "suspected_decline",
        "title": "昨日商品 GMV 较前一日下降超过 30%",
        "steps": [
            {"label": "昨日 GMV", "value": _decimal_string(current), "status": "evidence"},
            {"label": "前一日 GMV", "value": _decimal_string(previous), "status": "evidence"},
            {"label": "下单数", "value": int(order_count or 0), "status": "evidence"},
            {"label": "商品访客数", "value": None, "status": "missing"},
        ],
        "order_count_basis": "按商品、店铺及日期去重，排除取消订单",
        "missing": ["商品访客数", "转化率", "历史库存", "促销及价格变化"],
    }


def _payload(request, p):
    cache = getattr(request, "_permission_resolution_cache", None)
    if not check_user_permission(request.user, "sales_management.skus.view", cache=cache):
        raise PermissionDenied("缺少商品销售查看权限。")
    orders = SalesOrder.objects.filter(tenant=request.user.tenant)
    # Intersect both grants' row scopes, matching the sales operations workspace.
    orders = filter_sales_queryset(request.user, "sales_management.view", orders, permission_cache=cache)
    orders = filter_sales_queryset(request.user, "sales_management.skus.view", orders, permission_cache=cache)
    from .board_responsibility import restrict_orders
    orders = restrict_orders(request, orders)
    if p["platform"]:
        orders = orders.filter(platform__platform_type=p["platform"])
    if p["store_ids"]:
        orders = orders.filter(store_id__in=p["store_ids"])
    if p["store_id"]:
        orders = orders.filter(store_id=p["store_id"])
    if p["region"]:
        orders = orders.filter(store__country_code__iexact=p["region"])
    from apps.masterdata.exchange_rates import tenant_cny_rates
    rates = {k: Decimal(str(v["rate"])) for k, v in tenant_cny_rates(request.user.tenant).items() if v["rate"] and v["rate"] > 0}
    if p["currency"] not in rates:
        raise ValidationError({"currency": "展示币种缺少有效汇率。"})
    if p["product"]:
        orders = orders.filter(currency=p["source"])

    # Limit timestamp scanning to the requested and previous local date windows.
    utc_start = datetime.combine(p["previous_from"] - timedelta(days=1), time.min, tzinfo=UTC)
    utc_end = datetime.combine(p["date_to"] + timedelta(days=2), time.min, tzinfo=UTC)
    orders = orders.filter(created_at_utc__gte=utc_start, created_at_utc__lt=utc_end)
    # Resolve completion against the selected stores' own clocks. Keep the
    # store-zone probe inside the bounded timestamp envelope above.
    zone_names = orders.order_by().values_list("store__timezone", flat=True).distinct().iterator(chunk_size=500)
    period_orders = Q(pk__in=[])
    current_period = Q(pk__in=[])
    previous_period = Q(pk__in=[])
    for zone_name in zone_names:
        try:
            local_today = timezone.now().astimezone(ZoneInfo(zone_name)).date()
        except Exception as exc:
            raise ValidationError({"date_to": "店铺时区无效，无法确认日期是否结束。"}) from exc
        if p["date_to"] >= local_today:
            raise ValidationError({"date_to": "日期尚未在筛选范围内所有店铺结束，请选择历史日期。"})
        # Resolve civil midnights once per authorized zone, including DST boundaries.
        start, split, stop = (
            datetime.combine(day, time.min, ZoneInfo(zone_name)).astimezone(UTC)
            for day in (p["previous_from"], p["date_from"], p["date_to"] + timedelta(days=1))
        )
        period_orders |= Q(store__timezone=zone_name, created_at_utc__gte=start, created_at_utc__lt=stop)
        zone = Q(sales_order__store__timezone=zone_name)
        current_period |= zone & Q(sales_order__created_at_utc__gte=split)
        previous_period |= zone & Q(sales_order__created_at_utc__lt=split)
    orders = orders.filter(period_orders)
    if p["product"]:
        orders = orders.annotate(local_day=_local_day_expression(orders, "created_at_utc", "store__timezone"))
    from django.db.models import Case, When, Value, DecimalField
    items = SalesOrderItem.objects.filter(sales_order__in=orders).exclude(internal_sku__inventory_type="virtual")
    if p["product"]:
        items = items.filter(platform_product_id=p["product"])
    items = items.exclude(
        Q(platform_product_id__isnull=True) | Q(platform_product_id="")
    ).exclude(sales_order__normalized_status="cancelled").order_by()
    # Keep each source currency distinct for exact order drill-down.
    factors = {k: rates[p["currency"]] / rate for k, rate in rates.items()}
    grouped = items.filter(sales_order__currency__in=list(factors)).values(
        "sales_order__store_id", "sales_order__store__name", "sales_order__store__country_code",
        "sales_order__store__timezone", "sales_order__currency", "platform_product_id",
    ).annotate(
        units=Sum("quantity", filter=current_period),
        previous_units=Sum("quantity", filter=previous_period),
        sales=Sum("line_total_amount", filter=current_period),
        previous_sales=Sum("line_total_amount", filter=previous_period),
        order_count=Count("sales_order_id", filter=current_period, distinct=True),
        product_name=Max("item_name_snapshot"),
        tenant_id=Max("sales_order__tenant_id"), platform_id=Max("sales_order__platform_id"),
        image_variant_id=Max("platform_variant_id"), variant_count=Count("platform_variant_id", distinct=True),
    ).filter(
        sales__isnull=False, previous_sales__isnull=False, previous_sales__gt=0,
        sales__lt=F("previous_sales"),
    )
    if p["product"]:
        grouped = grouped.annotate(detail_platform=Max("sales_order__platform__platform_type"))
    # Selection and ordering happen after full SQL aggregation across all products.
    order_fields = ["-decline_amount", "sales_order__store_id", "platform_product_id"]
    if p["metric"] == "percent":
        # Ratios are computed in SQL so the complete filtered set is ranked before LIMIT.
        from django.db.models import ExpressionWrapper
        grouped = grouped.annotate(
            decline_amount=F("previous_sales") - F("sales"),
            # Explicit floating casts avoid SQLite's integer division during tests;
            # monetary output still uses Decimal arithmetic in Python.
            decline_ratio=ExpressionWrapper(
                Cast(F("previous_sales") - F("sales"), FloatField())
                / Cast(F("previous_sales"), FloatField()),
                output_field=FloatField(),
            ),
        )
        order_fields = ["-decline_ratio", "sales_order__store_id", "platform_product_id"]
    else:
        grouped = grouped.annotate(decline_amount=F("previous_sales") - F("sales"))
    if p["metric"] == "amount":
        fx = Case(*(When(sales_order__currency=k, then=Value(v)) for k,v in factors.items()),
                  output_field=DecimalField(max_digits=36, decimal_places=18))
        grouped = grouped.annotate(display_drop=F("decline_amount") * fx)
        order_fields[0] = "-display_drop"
    selected = list(grouped.order_by(*order_fields, "sales_order__currency")[:10])
    from apps.listings.models import PlatformProductDetail
    keys = Q(pk__in=[])
    for row in selected:
        keys |= Q(platform_id=row["platform_id"], store_id=row["sales_order__store_id"],
                  platform_product_id=row["platform_product_id"])
    images = {}
    for platform, store, product, url in PlatformProductDetail.objects.filter(
        keys, tenant_id=request.user.tenant_id).exclude(platform_image_url="").order_by("pk").values_list(
            "platform_id", "store_id", "platform_product_id", "platform_image_url"):
        if url and url.strip():
            images.setdefault((platform, store, product), url.strip())
    rows = []
    for row in selected:
        factor = factors[row["sales_order__currency"]]
        current, previous = row["sales"] * factor, row["previous_sales"] * factor
        change = (Decimal(current) - Decimal(previous)) * Decimal("100") / Decimal(previous)
        rows.append({
            "store_id": row["sales_order__store_id"],
            "store_name": row["sales_order__store__name"],
            "country": row["sales_order__store__country_code"],
            "currency": p["currency"], "source_currency": row["sales_order__currency"],
            "units": row["units"], "previous_units": row["previous_units"], "order_count": row["order_count"],
            "product_id": row["platform_product_id"],
            "product_name": row["product_name"] or "",
            "platform_image_url": images.get((row["platform_id"], row["sales_order__store_id"], row["platform_product_id"]), ""),
            "sales_amount": _decimal_string(current),
            "previous_sales_amount": _decimal_string(previous),
            "change_percent": _decimal_string(change),
            "decline_amount": _decimal_string(Decimal(previous) - Decimal(current)),
            "diagnosis": _diagnosis(current, previous, row["order_count"]) if (
                p["date_from"] == p["date_to"]
                and p["date_to"] == timezone.now().astimezone(ZoneInfo(row["sales_order__store__timezone"])).date() - timedelta(days=1)
                and change < Decimal("-30")
            ) else None,
        })
    if p["product"] and rows:
        rows[0]["evidence"] = _evidence(request, p, rows[0], items, orders, factors[p["source"]], selected[0]["sales_order__store__timezone"])
        if selected[0]["detail_platform"] == "tiktok":
            rows[0]["evidence"]["traffic"] = _product_traffic(request.user, p, rows[0])
        elif selected[0]["detail_platform"] == "shopee":
            rows[0]["evidence"]["item_ads"] = _item_ads(request, p, rows[0], factors[p["source"]])
    return {
        "filters": {
            "date_from": p["date_from"].isoformat(), "date_to": p["date_to"].isoformat(),
            "previous_from": p["previous_from"].isoformat(), "previous_to": p["previous_to"].isoformat(),
            "platform": p["platform"], "region": p["region"], "store_id": p["store_id"],
            "currency": p["currency"], "metric": p["metric"],
        },
        "rows": rows,
        "notices": [
            "同店、同链接按原币分别比较，按当前参考汇率统一折算；缺少汇率的币种不参与排行。",
            "仅比较两个期间均有销售记录且前期金额大于零的商品；缺失期间不按零处理。",
            "下降诊断仅适用于昨日单日；其他历史区间仅展示销售比较。",
            "诊断展示销售金额证据及未采集指标，不代表下降原因。",
        ],
    }


def _item_ads(request, p, row, factor):
    from django.db import DatabaseError, transaction
    from apps.integrations.models import ShopeeAdvertisingRecord
    from apps.reports.advertising_dataset import apply_advertising_scopes

    if not check_user_permission(request.user, "analytics.view", cache=getattr(request, "_permission_resolution_cache", None)):
        return []
    try:
        with transaction.atomic():
            facts = ShopeeAdvertisingRecord.objects.filter(
                tenant_id=request.user.tenant_id, store_id=row["store_id"], kind="gms_item",
                currency=p["source"], report_date=p["date_from"],
                data__item_id=str(row["product_id"]), data__period_start=p["date_from"].isoformat(),
                data__period_end=p["date_to"].isoformat())
            records = list(apply_advertising_scopes(request.user, facts).order_by("campaign_id").values_list("campaign_id", "data"))
    except (DatabaseError, PermissionDenied):
        return []
    return [_campaign_metrics(key, data, factor) for key, data in records]


def _campaign_metrics(key, data, factor):
    result = {"campaign": key}
    for field in ("impression", "clicks", "direct_order", "expense", "direct_cr", "direct_roi"):
        raw = data.get(field)
        if raw is None or raw == "":
            continue
        from decimal import InvalidOperation
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            continue
        if not value.is_finite():
            continue
        if field == "expense":
            value *= factor
        elif field == "direct_cr":
            value *= 100
        result[field] = _decimal_string(value)
    return result


def _product_traffic(user, p, row):
    from django.db import DatabaseError, transaction
    try:
        from .tiktok_product_evidence import product_traffic_section
    except ModuleNotFoundError as exc:
        if exc.name != "apps.sales_management.tiktok_product_evidence":
            raise
        return None
    try:
        with transaction.atomic():
            section = product_traffic_section(
                user, store_id=row["store_id"], product_id=row["product_id"],
                date_from=p["date_from"], date_to=p["date_to"],
            )
    except DatabaseError:
        return None
    if section.get("status") != "available":
        return None
    labels = {"曝光人数": "reach", "点击人数": "clicks", "点击下单率": "rate"}
    return {labels[m["label"]]: m["value"] for m in section["metrics"]
            if m["label"] in labels and m.get("value") is not None} or None


def _closing_stock(request, ids, site, day, zone):
    from .board_inventory import attach_board_inventory

    # Local midnight may shift by DST. Never substitute a different date.
    window = tuple(datetime.combine(day + timedelta(days=n), time.min, ZoneInfo(zone)).astimezone(UTC)
                   for n in (0, 1))
    children = [{"internal_sku_id": pk, "inventory_site": site} for pk in ids if pk]
    attach_board_inventory(request, [{"sku_ranking": children}], snapshot_window=window)
    stocks = [child["inventory"] for child in children]
    known = [x["available_qty"] for x in stocks if x.get("available_qty") is not None]
    return {"day": day.isoformat(), "qty": sum(known) if known else None,
            "partial": len(known) < len(ids) or any(x.get("partial") for x in stocks)}


def _evidence(request, p, row, items, orders, factor, zone):
    from .board_inventory import attach_board_inventory
    from .realtime_board import _attach_advertising, _empty_group
    from django.db import OperationalError
    result = {"stock": None, "spend": None, "roi": None, "stock_partial": False}
    # One lookup per distinct mapped SKU, never multiply shared stock by order count.
    try:
        ids = set(items.order_by().values_list("internal_sku_id", flat=True).distinct())
        if None in ids:
            from apps.listings.models import PlatformProductDetail
            mapped = PlatformProductDetail.objects.filter(
                tenant_id=request.user.tenant_id, store_id=p["store_id"],
                platform_product_id=p["product"], internal_sku__tenant_id=request.user.tenant_id,
            ).exclude(internal_sku__inventory_type="virtual").order_by().values_list("internal_sku_id", flat=True)
            ids.update(mapped.distinct())
        children = [{"internal_sku_id": pk, "inventory_site": row["country"]} for pk in ids if pk]
        attach_board_inventory(request, [{"sku_ranking": children}], bounded_skus=True)
        known = [x["inventory"]["available_qty"] for x in children if x["inventory"].get("available_qty") is not None]
        result["stock"] = sum(known) if known else None
        result["stock_partial"] = len(known) < len(ids) or any(x["inventory"].get("partial") for x in children)
    except OperationalError:
        result["stock_partial"] = True
    else:
        result["closing_stock"] = []
        for day in (p["previous_to"], p["date_to"]):
            try:
                point = _closing_stock(request, ids, row["country"], day, zone)
            except OperationalError:
                point = {"day": day.isoformat(), "qty": None, "partial": True}
            result["closing_stock"].append(point)
    if not check_user_permission(request.user, "analytics.view", cache=getattr(request, "_permission_resolution_cache", None)):
        return result
    try:
        period = orders.filter(local_day__range=(p["date_from"], p["date_to"]))
        amount = period.exclude(normalized_status="cancelled").aggregate(total=Sum("order_total_amount"))["total"]
        if amount is None:
            return result
        group = _empty_group(p["source"])
        shop = {"store_id": p["store_id"], "sales_amount": str(amount)}
        group["store_ranking"] = [shop]
        _attach_advertising(request, period, {p["source"]: group}, p["date_from"], p["date_to"],
                            {"store_id": str(p["store_id"]), "currency": p["source"]})
        if shop.get("ad_spend") is not None:
            result["spend"] = _decimal_string(Decimal(shop["ad_spend"]) * factor)
            result["roi"] = shop.get("store_roi")
    except OperationalError:
        pass
    return result


class BoardDeclinesView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        return success_response(_payload(request, _params(request)))
