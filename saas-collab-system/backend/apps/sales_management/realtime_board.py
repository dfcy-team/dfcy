"""Bounded, read-only aggregates for the sales realtime board."""
from datetime import date, timedelta
from collections import defaultdict
from decimal import Decimal
import logging
from types import SimpleNamespace

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Count, F, Max, Min, Q, Sum, Window
from django.utils import timezone
from django.db.models.functions import Coalesce, RowNumber
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.commerce.models import SalesOrderItem
from apps.integrations.models import ShopeeAdvertisingRecord
from apps.reports.advertising_dataset import _metric, advertising_queryset, filter_advertising_stores
from apps.permissions.models import DataScope
from apps.masterdata.models import StoreMaster
from apps.sales_management.reporting import _local_day_expression
from apps.sales_management.scopes import filter_sales_queryset
from apps.sales_management.views import (
    ZERO,
    _apply_dimensions,
    _decimal_string,
)
from apps.commerce.models import SalesOrder
from .board_products import attach_product_rankings


MAX_DATE_SPAN_DAYS = 31
logger = logging.getLogger(__name__)


def validate_board_store_ids(params):
    raw = params.get("store_ids") or ""
    single = params.get("store_id") or ""
    if raw and single:
        raise ValidationError({"store_ids": "请选择一种店铺筛选方式。"})
    ids = (raw or single).split(",") if raw or single else []
    if len(ids) > 500 or (single and len(ids) != 1) or any(
        not value.isascii() or not value.isdecimal() or len(value) > 19
        or not 1 <= int(value) <= 9223372036854775807 for value in ids
    ):
        raise ValidationError({"store_ids": "店铺编号必须为有效正整数，最多选择500家。"})
    return sorted(set(map(int, ids))) if raw else []


def _board_filters(request):
    allowed = {"date_from", "date_to", "platform", "store_id", "store_ids", "currency", "region", "defer_inventory", "inventory_only", "display_currency", "trend_mode"}
    if set(request.query_params) - allowed:
        raise ValidationError({"filters": "大屏只支持国家、平台、店铺、币种和起止日期筛选。"})
    if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
        raise ValidationError({"filters": "每个筛选项只能提供一个值。"})
    params = request.query_params.copy()
    # Match the workspace's configured business calendar used by the sales dashboard.
    from zoneinfo import ZoneInfo

    today = timezone.localdate(timezone=ZoneInfo(settings.SUPPLY_CHAIN_TIME_ZONE))
    start_raw = params.get("date_from") or today.isoformat()
    end_raw = params.get("date_to") or today.isoformat()
    try:
        start, end = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError({"date_from": "Expected ISO dates in YYYY-MM-DD format."}) from exc
    if start > end:
        raise ValidationError({"date_to": "date_to must be on or after date_from."})
    if (end - start).days + 1 > MAX_DATE_SPAN_DAYS:
        raise ValidationError({"date_to": f"Date range may not exceed {MAX_DATE_SPAN_DAYS} days."})
    params["date_from"], params["date_to"] = start.isoformat(), end.isoformat()

    if "trend_mode" in params and (
        params["trend_mode"] not in ("defer", "only") or params.get("inventory_only") == "1"
        or params.get("defer_inventory") != "1" or start != end
    ):
        raise ValidationError({"trend_mode": "趋势分区仅适用于单日销售查询。"})
    selected = validate_board_store_ids(params)
    if selected:
        params["store_ids"] = ",".join(map(str, selected))
    if params.get("currency"):
        params["currency"] = params["currency"].strip().upper()
        if not params["currency"].isascii() or not params["currency"].isalnum() or len(params["currency"]) > 8:
            raise ValidationError({"currency": "Currency must be a valid code."})
    if params.get("platform"):
        params["platform"] = params["platform"].strip().lower()
    if params.get("region"):
        params["region"] = params["region"].strip().upper()
        if not params["region"].isascii() or not params["region"].isalpha() or len(params["region"]) not in (2, 3):
            raise ValidationError({"region": "国家/地区代码必须是 2 或 3 位英文字母。"})
    return params, start, end


def _attach_history(request, scoped_orders, params, start, groups):
    from datetime import UTC, datetime
    from .board_shipping import attach_shipped_trend

    first, last = start - timedelta(days=7), start - timedelta(days=1)
    filters = params.copy()
    filters["date_from"], filters["date_to"] = first.isoformat(), last.isoformat()
    scope = SimpleNamespace(query_params=filters, user=request.user)
    history = _apply_dimensions(scoped_orders, scope, date_field="created_at_utc")
    # Reuse one local-hour aggregation for both charts. Cover UTC offsets on
    # either side of the date line without scanning orders to discover zones.
    zones = defaultdict(list)
    stores = StoreMaster.objects.filter(tenant=request.user.tenant)
    selected = params.get("store_ids") or params.get("store_id")
    if selected:
        stores = stores.filter(pk__in=selected.split(","))
    for zone, store_id in stores.order_by().values_list("timezone", "pk"):
        zones[zone].append(store_id)
    bucket = _local_day_expression(
        history, "created_at_utc", "store__timezone", hourly=True, timezone_store_ids=zones,
        start=datetime.combine(first - timedelta(days=1), datetime.min.time(), tzinfo=UTC),
        end=datetime.combine(start + timedelta(days=1), datetime.min.time(), tzinfo=UTC),
    )
    daily = {}
    for row in history.order_by().annotate(bucket=bucket).values("currency", "bucket").annotate(
        order_count=Count("pk"), sales_amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled")),
    ):
        currency, hour = row["currency"], row["bucket"]
        group = groups.setdefault(currency, _empty_group(currency))
        group["trend_granularity"] = "hour"
        amount = row["sales_amount"] or ZERO
        total = daily.setdefault((currency, hour.date()), [ZERO, 0])
        total[0] += amount
        total[1] += row["order_count"]
        if hour.date() == last:
            group.setdefault("previous_hourly_trend", []).append({
                "date": hour.strftime("%H:00"), "sales_amount": _decimal_string(amount), "order_count": row["order_count"],
            })
    for (currency, day), (amount, count) in sorted(daily.items()):
        groups[currency].setdefault("recent_trend", []).append({
            "date": day.isoformat(), "sales_amount": _decimal_string(amount), "order_count": count,
        })
    for group in groups.values():
        group.setdefault("previous_hourly_trend", []).sort(key=lambda row: row["date"])
    # Shipping dates are independent of order creation dates.
    attach_shipped_trend(_apply_dimensions(scoped_orders, scope, date_field=None), groups, first, last, _empty_group)


def realtime_board_payload(request):
    params, start, end = _board_filters(request)
    scoped_request = SimpleNamespace(
        user=request.user,
        query_params=params,
        _permission_resolution_cache=getattr(request, "_permission_resolution_cache", None),
    )
    orders = SalesOrder.objects.filter(tenant=request.user.tenant)
    orders = filter_sales_queryset(
        request.user, "sales_management.view", orders,
        permission_cache=scoped_request._permission_resolution_cache,
    )
    from .board_responsibility import restrict_orders, responsible_store_ids
    orders = restrict_orders(request, orders)
    scoped_orders = orders
    if params.get("trend_mode") == "only":
        history = {}
        _attach_history(request, scoped_orders, params, start, history)
        rows = list(history.values())
        target = params.get("display_currency")
        if target:
            from apps.masterdata.exchange_rates import tenant_cny_rates
            from .display_currency import aggregate_display_group
            rates = tenant_cny_rates(request.user.tenant)
            if target not in rates:
                raise ValidationError({"display_currency": "所选币种缺少可用汇率。"})
            merged = aggregate_display_group(rows, target, rates)
            rows = [merged] if merged else []
        fields = ("currency", "recent_trend", "previous_hourly_trend", "shipping_note")
        return {"currency_groups": [{k: row[k] for k in fields if k in row} for row in rows]}
    conflict_params = params.copy()
    conflict_params.pop("region", None)
    conflict_request = SimpleNamespace(
        user=request.user,
        query_params=conflict_params,
        _permission_resolution_cache=scoped_request._permission_resolution_cache,
    )
    country_check_orders = _apply_dimensions(orders, conflict_request, date_field="created_at_utc")
    # Limit the key scan to authorized store/time ranges before joining
    # platform and country. The final queries retain all original predicates.
    if start == end and params.get("display_currency") and (params.get("store_ids") or params.get("store_id") or params.get("platform")):
        time_params = conflict_params.copy()
        time_params.pop("platform", None)
        time_params.pop("currency", None)
        time_request = SimpleNamespace(
            user=request.user, query_params=time_params,
            _permission_resolution_cache=scoped_request._permission_resolution_cache,
        )
        keys = _apply_dimensions(scoped_orders, time_request, date_field="created_at_utc")
        if params.get("platform") and not (params.get("store_id") or params.get("store_ids")):
            # Use the order platform identity, including historical orders
            # whose store master has since changed.
            from apps.masterdata.models import PlatformMaster
            platforms = list(PlatformMaster.objects.filter(
                platform_type=params["platform"],
            ).values_list("pk", flat=True))
            keys = keys.filter(platform_id__in=platforms)
        scope_ids = list(keys.order_by().values_list("pk", flat=True)[:12001])
        if len(scope_ids) <= 12000:
            country_check_orders = country_check_orders.filter(pk__in=scope_ids)
    orders = _apply_dimensions(country_check_orders, scoped_request, date_field=None)
    valid_orders = orders.exclude(normalized_status="cancelled")
    ranking_orders = valid_orders
    if start == end and params.get("display_currency"):
        ids = list(valid_orders.order_by().values_list("pk", flat=True)[:12001])
        if len(ids) <= 12000:
            ranking_orders = ids

    groups = {}
    inventory_only = request.query_params.get("inventory_only") == "1"
    if not inventory_only:
        for row in orders.order_by().values("currency").annotate(
            order_count=Count("pk"),
            valid_order_count=Count("pk", filter=~Q(normalized_status="cancelled")),
            sales_amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled")),
        ):
            group = _empty_group(row["currency"])
            group.update({
                "sales_amount": _decimal_string(row["sales_amount"] or ZERO),
                "order_count": int(row["order_count"] or 0),
                "valid_order_count": int(row["valid_order_count"] or 0),
            })
            groups[row["currency"]] = group

        store_units = {}
        for row in SalesOrderItem.objects.filter(sales_order__in=ranking_orders).order_by().values(
            "sales_order__currency", "sales_order__store_id"
        ).annotate(units=Sum("quantity")):
            target = groups.setdefault(row["sales_order__currency"], _empty_group(row["sales_order__currency"]))
            target["units_sold"] += int(row["units"] or 0)
            store_units[(row["sales_order__currency"], row["sales_order__store_id"])] = int(row["units"] or 0)

        from zoneinfo import ZoneInfo
        hourly = start == end == timezone.localdate(timezone=ZoneInfo(settings.SUPPLY_CHAIN_TIME_ZONE))
        for group in groups.values():
            group["trend_granularity"] = "hour" if hourly else "day"
            group["trend_note"] = "按店铺当地小时汇总已拉取数据；无观测小时不补零，有在途数据，后续同步后将更新。" if hourly else "按店铺当地日期汇总。"
        local_day = _local_day_expression(orders, "created_at_utc", "store__timezone", hourly=hourly)
        for row in orders.order_by().annotate(local_day=local_day).values("currency", "local_day").annotate(
            order_count=Count("pk"),
            sales_amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled")),
        ):
            target = groups.setdefault(row["currency"], _empty_group(row["currency"]))
            target["trend"].append({
                "date": row["local_day"].strftime("%H:00") if hourly else row["local_day"].isoformat(),
                "sales_amount": _decimal_string(row["sales_amount"] or ZERO),
                "order_count": int(row["order_count"] or 0),
            })

        if hourly and params.get("trend_mode") != "defer":
            _attach_history(request, scoped_orders, params, start, groups)

        store_rankings = orders.order_by().values(
            "currency", "store_id", "store__name", "store__country_code"
        ).annotate(
            sales_amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled"), default=ZERO),
            order_count=Count("pk"),
            valid_order_count=Count("pk", filter=~Q(normalized_status="cancelled")),
        ).filter(valid_order_count__gt=0).order_by("currency", "-sales_amount", "store_id")
        for row in store_rankings:
            group = groups.setdefault(row["currency"], _empty_group(row["currency"]))
            ranking = group.setdefault("store_rankings", {"sales_amount": [], "order_count": [], "units_sold": []})
            item = {
                "store_id": row["store_id"],
                "store_name": row["store__name"],
                "country_code": row["store__country_code"],
                "sales_amount": _decimal_string(row["sales_amount"] or ZERO),
                "order_count": int(row["order_count"] or 0),
                "units_sold": store_units.get((row["currency"], row["store_id"]), 0),
            }
            group["store_ranking"].append(item)
            ranking["sales_amount"].append(item)
            ranking["order_count"].append(item)
            ranking["units_sold"].append(item)
        for group in groups.values():
            ranked = group.get("store_rankings", {}).get("order_count", [])
            ranked.sort(key=lambda item: (-item["order_count"], item["store_id"]))
            group.get("store_rankings", {}).get("units_sold", []).sort(key=lambda item: (-item["units_sold"], item["store_id"]))

    sku_rows = SalesOrderItem.objects.filter(sales_order__in=ranking_orders).order_by().annotate(
        board_sku=Coalesce("internal_sku__sku_code", "seller_sku"),
    ).values(
        "sales_order__currency", "board_sku"
    ).annotate(
        sales_amount=Sum("line_total_amount"),
        units_sold=Sum("quantity"),
        name=Max("item_name_snapshot"),
        mapped_count=Count("pk", filter=Q(internal_sku__isnull=False)),
        line_count=Count("pk"),
        mapped_sku_id=Max("internal_sku_id"),
        site_min=Min("sales_order__store__country_code"),
        site_max=Max("sales_order__store__country_code"),
        inventory_type_value=Max("internal_sku__inventory_type"),
    ).annotate(rank=Window(
        expression=RowNumber(), partition_by=[F("sales_order__currency")], order_by=[F("sales_amount").desc(), F("board_sku").asc()]
    ), units_rank=Window(
        expression=RowNumber(), partition_by=[F("sales_order__currency")], order_by=[F("units_sold").desc(), F("board_sku").asc()]
    )).filter(Q(rank__lte=10) | Q(units_rank__lte=10)).order_by("sales_order__currency", "rank")
    for row in sku_rows:
        currency = row["sales_order__currency"]
        target = groups.setdefault(currency, _empty_group(currency))
        ranking = target.setdefault("sku_rankings", {"sales_amount": [], "units_sold": []})
        item = {
            "sku": row["board_sku"] or "",
            "name": row["name"] or row["board_sku"] or "",
            "sales_amount": _decimal_string(row["sales_amount"] or ZERO),
            "units_sold": int(row["units_sold"] or 0),
            "internal_sku_id": row["mapped_sku_id"] if row["mapped_count"] == row["line_count"] else None,
            "inventory_site": row["site_min"] if row["site_min"] == row["site_max"] else None,
            "inventory_type": row["inventory_type_value"],
            "product_classification_note": "按销售明细 SKU 聚合；未映射/未分类商品不作推断。",
        }
        if row["rank"] <= 10:
            target["sku_ranking"].append(item)
            ranking["sales_amount"].append(item)
        if row["units_rank"] <= 10:
            ranking["units_sold"].append({**item, "_rank": row["units_rank"]})
    for group in groups.values():
        ranked = group.get("sku_rankings", {}).get("units_sold", [])
        ranked.sort(key=lambda item: item["_rank"])
        for item in ranked:
            del item["_rank"]

    # Converted rankings are computed from all lines below, never from a
    # per-currency top ten that would be discarded immediately afterwards.
    if not params.get("display_currency"):
        attach_product_rankings(ranking_orders, groups, request.user.tenant_id,
                                collect_category_sales=inventory_only, include_images=not inventory_only)

    if not inventory_only:
        # Advertising requires an independent analytics grant. Even with that grant,
        # shop_daily currently has no completeness watermark suitable for a rate.
        ads_allowed = check_user_permission(
            request.user, "analytics.view", cache=getattr(request, "_permission_resolution_cache", None)
        )
        if ads_allowed:
            _attach_advertising(request, orders, groups, start, end, params, country_check_orders=country_check_orders, scoped_orders=scoped_orders)
        else:
            reason = "暂无广告数据查看权限。"
            status = "permission_missing"
            for group in groups.values():
                group["ad_status"], group["ad_reason"] = status, reason
        for group in groups.values():
            group["trend"].sort(key=lambda item: item["date"])
            group["product_classification_note"] = (
                "商品维度金额按有效订单行金额汇总，不含订单层运费等金额；"
                "系统 SPU/SKU 使用内部映射，类目使用商品系统类目树，未映射与未分类分开统计。"
            )

    source_currency_groups = list(groups.values())
    for source_group in source_currency_groups:
        source_group["ad_sales_amount"] = source_group.get("ad_rate_sales_amount")
    display_currency = params.get("display_currency")
    if display_currency:
        from apps.masterdata.exchange_rates import tenant_cny_rates
        from .display_currency import aggregate_display_group

        rates = tenant_cny_rates(request.user.tenant)
        if display_currency not in rates:
            raise ValidationError({"display_currency": "所选币种缺少可用汇率。"})
        displayed = aggregate_display_group(source_currency_groups, display_currency, rates)
        groups = {display_currency: displayed} if displayed else {}
        if displayed:
            displayed["product_rankings"] = {}
            attach_product_rankings(
                ranking_orders, groups, request.user.tenant_id,
                collect_category_sales=inventory_only,
                display_currency=display_currency, rates=rates, include_images=not inventory_only,
            )

    defer_inventory = request.query_params.get("defer_inventory") == "1"
    added_categories = {}
    if inventory_only or not defer_inventory:
        from .board_inventory import add_stock_only_categories, attach_board_inventory
        try:
            # Isolate optional inventory reads even under an enclosing DB transaction.
            with transaction.atomic():
                if inventory_only:
                    from .scopes import filter_quality_store_queryset

                    stores = filter_quality_store_queryset(
                        request.user, "sales_management.view", StoreMaster.objects.filter(tenant=request.user.tenant),
                    )
                    if params.get("store_ids"):
                        stores = stores.filter(pk__in=params["store_ids"].split(","))
                    responsible = responsible_store_ids(request)
                    if responsible is not None:
                        stores = stores.filter(pk__in=responsible)
                    for param, field in (("region", "country_code"), ("platform", "platform__platform_type"), ("store_id", "pk")):
                        if params.get(param):
                            stores = stores.filter(**{field: params[param]})
                    if params.get("currency"):
                        stores = stores.filter(currency=params["currency"])
                    countries_by_currency = defaultdict(set)
                    for currency, country in stores.order_by().values_list("currency", "country_code").distinct():
                        if currency and country:
                            groups.setdefault(display_currency or currency, _empty_group(display_currency or currency))
                            countries_by_currency[display_currency or currency].add(country)
                    added_categories = add_stock_only_categories(request, groups, countries_by_currency)
                metric_orders = _apply_dimensions(scoped_orders, scoped_request, date_field=None) if inventory_only else None
                attach_board_inventory(request, groups, metric_orders=metric_orders)
        except DatabaseError:
            logger.warning("Sales board inventory read unavailable", exc_info=True)
            for group in groups.values():
                from .board_inventory import _rows as inventory_rows
                for row in inventory_rows(group):
                    row["inventory"] = {
                        "available_qty": None, "status": "unavailable", "label": "库存读取暂不可用",
                        "basis": "同站点已匹配仓共享库存", "warehouses": [],
                        "coverage_days": None, "coverage_reason": "库存数据暂不可用，暂不计算",
                    }

    stock_only_categories = defaultdict(dict)
    for (currency, metric), additions in added_categories.items():
        rows = groups[currency]["product_rankings"]["category"][metric]
        selected = [
            row for row in additions
            if any((row.get("inventory", {}).get(field) or 0) > 0 for field in ("available_qty", "in_transit_qty"))
        ]
        rows[:] = [row for row in rows if row not in additions or row in selected]
        if selected:
            stock_only_categories[currency][metric] = selected

    if inventory_only:
        return {
            "inventory_only": True,
            **({"stock_only_categories": stock_only_categories} if stock_only_categories else {}),
            "inventory_by_currency": {
                currency: {
                    dimension: {
                        metric: {
                            row.get("key", row.get("sku")): row["inventory"]
                            for row in rows if "inventory" in row
                        }
                        for metric, rows in metrics.items()
                    }
                    for dimension, metrics in {
                        "legacy": group.get("sku_rankings", {}),
                        **group.get("product_rankings", {}),
                    }.items()
                }
                for currency, group in groups.items()
            },
        }

    from .cny_summary import cny_summary, cny_store_rankings
    for group in groups.values():
        group["ad_sales_amount"] = group.get("ad_rate_sales_amount")
    currency_groups = [groups[currency] for currency in sorted(groups)]
    return {
        "filters": {
            "date_from": start.isoformat(),
            "date_to": end.isoformat(),
            "platform": params.get("platform") or None,
            "store_id": params.get("store_id") or None,
            "store_ids": params.get("store_ids") or None,
            "currency": params.get("currency") or None,
            "region": params.get("region") or None,
        },
        "currency_groups": currency_groups,
        **({"history_deferred": True} if hourly and params.get("trend_mode") == "defer" else {}),
        **({"display_currency": display_currency, "available_display_currencies": sorted(rates)} if display_currency else {}),
        "all_store_rankings": cny_store_rankings(request, source_currency_groups),
        **({"inventory_deferred": True} if defer_inventory else {}),
        "cny_summary": cny_summary(request, source_currency_groups, "sales_amount", "ad_sales_amount", "ad_spend"),
        "product_classification_note": "商品维度按销售行汇总，不区分主商品/套装组成；使用商品系统类目树，并单列未映射与未分类。",
        "notices": [],
    }


def _empty_group(currency):
    return {
        "currency": currency,
        "sales_amount": "0",
        "order_count": 0,
        "valid_order_count": 0,
        "units_sold": 0,
        "ad_spend": None,
        "ad_clicks": None,
        "ad_clicks_observed_count": 0,
        "ad_clicks_partial": False,
        "ad_rate": None,
        "store_roi": None,
        "ad_status": "unverified",
        "ad_reason": "广告数据待齐，暂不计算费率。",
        "trend": [],
        "store_ranking": [],
        "sku_ranking": [],
        "ad_coverage": {"covered_store_count": 0, "expected_store_count": 0,
                        "covered_day_count": 0, "expected_day_count": 0},
        "ad_rate_sales_amount": None,
        "product_classification_note": "销量为销售明细数量，不区分主商品/套装组成；未映射分类不作推断。",
    }


def _attach_advertising(request, orders, groups, start, end, params, *, country_check_orders=None, scoped_orders=None):
    # Intersect the two permissions at the store layer. This includes permitted stores
    # with advertising spend even when they had no sales in the selected period.
    candidate_stores = StoreMaster.objects.filter(tenant=request.user.tenant)
    if params.get("store_ids"):
        candidate_stores = candidate_stores.filter(pk__in=params["store_ids"].split(","))
    if params.get("store_id"):
        candidate_stores = candidate_stores.filter(pk=params["store_id"])
    if params.get("platform"):
        candidate_stores = candidate_stores.filter(platform__platform_type=params["platform"])
    if params.get("region"):
        candidate_stores = candidate_stores.filter(country_code=params["region"])
    sales_scopes = get_permission_data_scopes(
        request.user, "sales_management.view", resource_code="sales_management.sales",
        cache=getattr(request, "_permission_resolution_cache", None),
    )
    if not request.user.is_superuser and not any(scope["scope_type"] == DataScope.ScopeType.ALL for scope in sales_scopes):
        sales_allowed = Q(pk__in=[])
        for scope in sales_scopes:
            if scope["scope_type"] != DataScope.ScopeType.CUSTOM:
                continue
            config = scope.get("config") or {}
            branch = Q()
            constrained = False
            for key, field in (("store_ids", "pk"), ("platforms", "platform__platform_type"), ("regions", "country_code")):
                values = config.get(key) or []
                if values:
                    branch &= Q(**{f"{field}__in": values})
                    constrained = True
            if constrained:
                sales_allowed |= branch
        candidate_stores = candidate_stores.filter(sales_allowed)

    from .board_responsibility import responsible_store_ids
    responsible = responsible_store_ids(request)
    if responsible is not None:
        candidate_stores = candidate_stores.filter(pk__in=responsible)
    allowed_store_ids = list(filter_advertising_stores(request.user, candidate_stores).order_by().values_list("id", flat=True))
    filters = {"date_from": start.isoformat(), "date_to": end.isoformat(), "platform": "shopee"}
    if params.get("currency"):
        filters["currency"] = params["currency"]
    authorized_ads = advertising_queryset(request, filters, "analytics.view")
    if not allowed_store_ids:
        for group in groups.values():
            group["ad_status"] = "scope_empty"
            group["ad_reason"] = "销售与 analytics 数据范围没有共同店铺。"
        return

    facts = authorized_ads.filter(
        kind="shop_daily", store_id__in=allowed_store_ids
    )
    ad_store_currency = list(StoreMaster.objects.filter(
        tenant=request.user.tenant, id__in=allowed_store_ids, platform__platform_type="shopee"
    ).order_by().values_list("id", "currency"))
    if start == end and ad_store_currency:
        from apps.reports.advertising_dataset import apply_advertising_scopes, filter_advertising_dimensions
        hourly_facts = ShopeeAdvertisingRecord.objects.filter(
            tenant=request.user.tenant, store__tenant=request.user.tenant,
            kind="shop_hourly", report_date=start,
        )
        hourly_facts = apply_advertising_scopes(request.user, hourly_facts)
        hourly_facts = filter_advertising_dimensions(hourly_facts, filters)
        hourly_sales_orders = orders.exclude(normalized_status="cancelled")
        local_hour = _local_day_expression(hourly_sales_orders, "created_at_utc", "store__timezone", hourly=True)
        hourly_sales = {}
        for row in hourly_sales_orders.order_by().annotate(local_hour=local_hour).values(
            "store_id", "currency", "store__timezone", "local_hour"
        ).annotate(sales_amount=Sum("order_total_amount")):
            hourly_sales[(row["store_id"], row["currency"], row["local_hour"].hour)] = {
                "timezone": row["store__timezone"], "sales_amount": row["sales_amount"],
            }
        _attach_hourly_advertising(hourly_facts, allowed_store_ids, groups, start, hourly_sales)
    # Keep TikTok GMVMax separate from Shopee DailySpend in the board payload.
    # The common helper applies analytics and integration scopes and reads only
    # the latest audited stored snapshots.
    tk_rows = list(StoreMaster.objects.filter(tenant=request.user.tenant,
        id__in=allowed_store_ids, platform__platform_type="tiktok"
    ).order_by().values("id", "currency"))
    tk_spend, tk_incomplete, tk_available = ({}, set(), False)
    from apps.masterdata.models import PlatformMaster
    platform_ids = defaultdict(list)
    for platform_id, kind in PlatformMaster.objects.filter(
        platform_type__in=["shopee", "tiktok"]
    ).values_list("pk", "platform_type"):
        platform_ids[kind].append(platform_id)
    if tk_rows:
        from apps.sales_management.tiktok_gmvmax import gmvmax_spend
        sales_currencies = defaultdict(set)
        # Currency identity must come from all historical tenant/store orders,
        # independently of the board's date, region, and currency filters.
        store_ids = sorted(item["id"] for item in tk_rows)
        for offset in range(0, len(store_ids), 5):
            history = SalesOrder.objects.filter(
                tenant=request.user.tenant, store_id__in=store_ids[offset:offset + 5],
                platform_id__in=platform_ids["tiktok"],
            ).order_by().values_list("store_id", "currency").distinct()
            for store_id, currency in history:
                sales_currencies[store_id].add(currency)
        tk_targets = {row["id"]: (next(iter(sales_currencies[row["id"]]))
                                   if len(sales_currencies[row["id"]]) == 1 else
                                   (row["currency"] if not sales_currencies[row["id"]] else None))
                      for row in tk_rows}
        tk_spend, tk_incomplete, tk_available = gmvmax_spend(
            request.user, tk_rows, start, end,
            target_currencies=tk_targets,
        )
    # The panel can show a prior business day. Never feed it into the
    # selected day's group totals, order ranking, hourly series or coverage.
    from zoneinfo import ZoneInfo
    business_today = timezone.localdate(timezone=ZoneInfo(settings.SUPPLY_CHAIN_TIME_ZONE))
    previous_day = None
    panel_spend, panel_missing = tk_spend, tk_incomplete
    previous_sales = {}
    if tk_rows and start == end == business_today and scoped_orders is not None:
        previous_day = start - timedelta(days=1)
        panel_spend, panel_missing, _ = gmvmax_spend(
            request.user, tk_rows, previous_day, previous_day, target_currencies=tk_targets,
        )
        previous_params = params.copy()
        previous_params["date_from"] = previous_params["date_to"] = previous_day.isoformat()
        previous_scope = SimpleNamespace(user=request.user, query_params=previous_params)
        covered = {sid for sid, day, _ in panel_spend if day == previous_day.isoformat()}
        if covered:
            previous_orders = _apply_dimensions(
                scoped_orders.filter(store_id__in=covered, platform_id__in=platform_ids["tiktok"]),
                previous_scope, date_field="created_at_utc",
            ).exclude(normalized_status="cancelled")
            for sale in previous_orders.order_by().values("store_id", "currency").annotate(total=Sum("order_total_amount")):
                code = sale["currency"]
                if (sale["store_id"], previous_day.isoformat(), code) in panel_spend:
                    previous_sales[code] = previous_sales.get(code, ZERO) + Decimal(sale["total"] or 0)
    rows = list(facts.order_by().values("store_id", "currency", "report_date").annotate(
        ad_spend=Sum(_metric("expense")),
        valid_expense_count=Count(_metric("expense")),
        ad_clicks=Sum(_metric("clicks")),
        valid_clicks_count=Count(_metric("clicks")),
        fact_count=Count("pk"),
    ).order_by("store_id", "report_date", "currency"))

    country_check_orders = country_check_orders if country_check_orders is not None else orders
    # Include cancelled-only currencies in the conflict check as before.
    shopee_orders = orders.filter(platform_id__in=platform_ids["shopee"])
    shopee_totals = list(shopee_orders.order_by().values(
        "store_id", "currency"
    ).annotate(
        valid_order_count=Count("pk", filter=~Q(normalized_status="cancelled")),
        amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled")),
    ))
    order_currencies = {row["currency"] for row in shopee_totals}
    country_conflict_pairs = set(country_check_orders.filter(
        store_id__in=allowed_store_ids, platform_id__in=platform_ids["shopee"],
        currency__in=order_currencies,
    ).exclude(normalized_status="cancelled").exclude(region="").filter(
        ~Q(region__iexact=F("store__country_code"))
    ).order_by().values_list("store_id", "currency").distinct())
    country_conflict_currencies = {code for _, code in country_conflict_pairs}
    scoped_sales_by_currency = {}
    for row in shopee_totals:
        if row["valid_order_count"]:
            if row["store_id"] in allowed_store_ids:
                scoped_sales_by_currency[row["currency"]] = (
                    scoped_sales_by_currency.get(row["currency"], ZERO) + Decimal(row["amount"] or 0)
                )
    shopee_sales_by_currency = dict(scoped_sales_by_currency)
    tiktok_sales_by_currency = {}
    tiktok_spend_store_ids = {sid for sid, _, _ in tk_spend}
    if tiktok_spend_store_ids:
        for row in orders.filter(platform_id__in=platform_ids["tiktok"], store_id__in=tiktok_spend_store_ids).order_by().values("currency").annotate(
            valid_order_count=Count("pk", filter=~Q(normalized_status="cancelled")),
            amount=Sum("order_total_amount", filter=~Q(normalized_status="cancelled")),
        ):
            if row["valid_order_count"]:
                scoped_sales_by_currency[row["currency"]] = scoped_sales_by_currency.get(row["currency"], ZERO) + Decimal(row["amount"] or 0)
                tiktok_sales_by_currency[row["currency"]] = Decimal(row["amount"] or 0)
    by_currency = {}
    for row in rows:
        target = by_currency.setdefault(row["currency"], {"amount": Decimal("0"), "covered": set(), "valid_count": 0, "count": 0, "clicks": 0, "clicks_count": 0})
        target["count"] += row["fact_count"]
        target["covered"].add((row["store_id"], row["report_date"].isoformat()))
        target["valid_count"] += row["valid_expense_count"]
        if row["ad_spend"] is not None:
            target["amount"] += Decimal(row["ad_spend"] or 0)
        if row["ad_clicks"] is not None:
            target["clicks"] += row["ad_clicks"]
        target["clicks_count"] += row["valid_clicks_count"]

    store_spend = {}
    for row in rows:
        if row["ad_spend"] is not None:
            key = (row["store_id"], row["currency"])
            store_spend[key] = store_spend.get(key, ZERO) + Decimal(row["ad_spend"])
    for (sid, day, code), amount in tk_spend.items():
        key = (sid, code)
        store_spend[key] = store_spend.get(key, ZERO) + Decimal(amount)
    for code, group in groups.items():
        for item in group.get("store_ranking", []):
            spend = store_spend.get((item["store_id"], code))
            item["ad_spend"] = _decimal_string(spend) if spend is not None else None
            item["roi_comparable"] = (item["store_id"], code) not in country_conflict_pairs
            item["store_roi"] = _decimal_string(Decimal(item["sales_amount"]) / spend) if spend and spend > 0 and item["roi_comparable"] else None
            item["roi_reason"] = ("订单国家与店铺国家不一致，ROI 暂不计算" if not item["roi_comparable"] else
                                  "按已拉取广告数据计算，可能有在途数据" if spend and spend > 0 else
                                  "广告花费非正数，无法计算" if spend is not None else "暂无已拉取广告数据或无查看权限")

    date_count = (end - start).days + 1
    for currency, group in groups.items():
        group["ad_store_ids"] = sorted({store_id for store_id, code in ad_store_currency if code == currency})
        tk_ids = sorted(row["id"] for row in tk_rows if tk_targets.get(row["id"]) == currency and
                        any((row["id"], day.isoformat(), currency) in tk_spend
                            for day in (start + timedelta(days=offset) for offset in range((end-start).days + 1))))
        tk_amount = sum((amount for (sid, _, code), amount in tk_spend.items() if code == currency and sid in tk_ids), Decimal("0"))
        group["tiktok_ad_store_ids"] = tk_ids
        group["tiktok_ad_spend"] = _decimal_string(tk_amount) if tk_ids else None
        group["ad_platforms"] = sorted(set((["shopee"] if group["ad_store_ids"] else []) + (["tiktok"] if tk_ids else [])))
        expected_pairs = {
            (store_id, (start + timedelta(days=offset)).isoformat())
            for store_id, store_currency_code in ad_store_currency if store_currency_code == currency
            for offset in range(date_count)
        }
        observed = by_currency.get(currency, {"amount": Decimal("0"), "covered": set(), "valid_count": 0, "count": 0, "clicks": 0, "clicks_count": 0})
        comparable_platform = currency not in country_conflict_currencies
        panel_ids = sorted({sid for sid, day, code in panel_spend
                            if code == currency and (not previous_day or day == previous_day.isoformat())})
        panel_cost = sum((cost for (sid, day, code), cost in panel_spend.items()
                          if code == currency and sid in panel_ids and (not previous_day or day == previous_day.isoformat())), ZERO)
        panel_sales = previous_sales if previous_day else tiktok_sales_by_currency
        platform_rows = []
        for platform, title, amount, known, sales, store_ids, clicks in (
            ("shopee", "Shopee", observed["amount"], bool(observed["valid_count"]),
             shopee_sales_by_currency.get(currency, ZERO), group["ad_store_ids"],
             observed["clicks"] if observed["clicks_count"] else None),
            ("tiktok", "TikTok", panel_cost, bool(panel_ids),
             panel_sales.get(currency, ZERO), panel_ids, None),
        ):
            if not store_ids:
                continue
            platform_rows.append({
                **({"report_day": previous_day.isoformat()} if platform == "tiktok" and previous_day else {}),
                "platform": platform, "label": title,
                "ad_spend": _decimal_string(amount) if known else None,
                "sales_amount": _decimal_string(sales),
                "store_roi": _decimal_string(sales / amount) if known and amount and comparable_platform else None,
                "clicks": clicks, "store_ids": store_ids,
                "scope": "Shopee 店铺日报" if platform == "shopee" else "TikTok 已审计广告快照",
                "partial": (not expected_pairs <= observed["covered"]) if platform == "shopee" else bool(panel_missing),
            })
        group["advertising_platforms"] = platform_rows
        # GMVMax is a distinct TikTok metric, but contributes to the shared
        # currency spend and ROI totals alongside Shopee daily spend.
        observed["amount"] += tk_amount
        if tk_ids:
            observed["valid_count"] += 1
            observed["count"] += 1
        covered = expected_pairs & observed["covered"]
        coverage = group["ad_coverage"]
        coverage["covered_store_count"] = len({store for store, _ in covered})
        coverage["expected_store_count"] = len({store for store, _ in expected_pairs})
        coverage["covered_day_count"] = len({day for _, day in covered})
        coverage["expected_day_count"] = date_count
        group["ad_spend"] = _decimal_string(observed["amount"]) if observed["valid_count"] else None
        group["ad_clicks"] = observed["clicks"] if observed["clicks_count"] else None
        group["ad_clicks_observed_count"] = observed["clicks_count"]
        group["ad_clicks_partial"] = bool(observed["clicks_count"] and observed["clicks_count"] < observed["count"])
        group["ad_rate_sales_amount"] = _decimal_string(scoped_sales_by_currency.get(currency, ZERO))
        group["ad_rate_platform_scope"] = "、".join((["已授权 Shopee 店铺"] if group["ad_store_ids"] else []) + (["已授权 TikTok GMVMax 店铺"] if tk_ids else []))
        if tk_incomplete and tk_available and (tk_ids or panel_ids):
            group["ad_reason"] = "TikTok GMVMax 汇率缺失或集成范围受限，当前仅显示可确认的已知费用。"
        elif tk_incomplete and (tk_ids or panel_ids):
            group["ad_reason"] = "TikTok GMVMax 汇率缺失或集成范围受限，当前仅显示可确认的已知费用。"
        comparable = currency not in country_conflict_currencies
        if comparable and observed["valid_count"]:
            denominator = Decimal(group["ad_rate_sales_amount"])
            group["ad_rate"] = _decimal_string(observed["amount"] / denominator * 100) if denominator else None
            group["store_roi"] = _decimal_string(denominator / observed["amount"]) if observed["amount"] else None
            complete = bool(expected_pairs and expected_pairs <= observed["covered"]
                            and observed["valid_count"] == observed["count"])
            group["ad_status"] = "reference_unverified" if end < business_today and complete else "estimated"
            group["ad_reason"] = ("按已入库日报计算，后续补采可能调整。" if group["ad_status"] == "reference_unverified"
                                  else "按当前已入库广告数据暂估；部分费用字段、店铺或日期尚未拉取，补采后可能调整。")
        else:
            group["ad_status"] = "partial" if observed["covered"] else "unavailable"
            if currency in country_conflict_currencies:
                group["ad_status"] = "unavailable"
                group["ad_reason"] = "订单国家与店铺国家不一致，广告费率与整店 ROI 暂不计算。"
            elif end >= business_today:
                group["ad_reason"] = "当日广告数据尚未齐全，暂不计算费率。"
            else:
                group["ad_reason"] = "广告数据待齐，暂不计算费率。"

        if tk_incomplete and (tk_ids or panel_ids):
            group["ad_reason"] += " TikTok 广告（优先已验证 GMV Max，否则普通竞价）部分数据缺日、缺汇率、映射或身份不一致，或多币种无法分摊；仅显示已确认金额，存在在途数据。"
            if group["ad_spend"] is not None:
                group["ad_status"] = "estimated"


def _attach_hourly_advertising(authorized_ads, allowed_store_ids, groups, report_day, hourly_sales=None):
    """Expose observed hourly facts separately; their coverage is intentionally unknown."""
    rows = authorized_ads.filter(
        kind="shop_hourly", store_id__in=allowed_store_ids, report_date=report_day,
    ).order_by().values("store_id", "currency", "report_timezone", "data")
    hourly = {}
    for row in rows:
        data = row["data"] or {}
        hour = data.get("hour")
        if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
            continue
        currency = row["currency"]
        bucket = hourly.setdefault(currency, {"hours": {}, "stores": set(), "timezones": set()})
        key = (row["store_id"], hour)
        aggregate = bucket["hours"].setdefault(key, {
            "expense": Decimal("0"), "expense_count": 0, "clicks": 0, "clicks_count": 0,
            "expense_timezones": set(),
        })
        expense = data.get("expense")
        clicks = data.get("clicks")
        if expense is not None:
            try:
                value = Decimal(str(expense))
                if value.is_finite() and value >= 0:
                    aggregate["expense"] += value
                    aggregate["expense_count"] += 1
                    aggregate["expense_timezones"].add(row["report_timezone"])
            except Exception:
                pass
        if clicks is not None:
            try:
                value = Decimal(str(clicks))
                if value.is_finite() and value >= 0 and value == value.to_integral_value():
                    aggregate["clicks"] += int(value)
                    aggregate["clicks_count"] += 1
            except (TypeError, ValueError, ArithmeticError):
                pass
        bucket["stores"].add(row["store_id"])
        if row["report_timezone"]:
            bucket["timezones"].add(row["report_timezone"])

    for currency, group in groups.items():
        bucket = hourly.get(currency, {"hours": {}, "stores": set(), "timezones": set()})
        by_hour = {}
        for (store_id, hour), metrics in bucket["hours"].items():
            summary = by_hour.setdefault(hour, {
                "expense": Decimal("0"), "expense_count": 0, "clicks": 0, "clicks_count": 0,
                "store_count": 0, "matched_sales": Decimal("0"), "sales_complete": True,
            })
            summary["expense"] += metrics["expense"]
            summary["expense_count"] += metrics["expense_count"]
            summary["clicks"] += metrics["clicks"]
            summary["clicks_count"] += metrics["clicks_count"]
            summary["store_count"] += 1
            if metrics["expense_count"]:
                observation = (hourly_sales or {}).get((store_id, currency, hour))
                timezones = metrics["expense_timezones"]
                if (not observation or observation["sales_amount"] is None or not timezones
                        or timezones != {observation["timezone"]}):
                    summary["sales_complete"] = False
                else:
                    summary["matched_sales"] += observation["sales_amount"]
        group["hourly_advertising"] = {
            "date": report_day.isoformat(),
            "observed_expense": _decimal_string(sum((v["expense"] for v in by_hour.values()), Decimal("0"))) if any(v["expense_count"] for v in by_hour.values()) else None,
            "observed_clicks": sum(v["clicks"] for v in by_hour.values()) if any(v["clicks_count"] for v in by_hour.values()) else None,
            "observed_store_count": len(bucket["stores"]),
            "observed_store_hour_count": len(bucket["hours"]),
            "timezones": sorted(bucket["timezones"]),
            "coverage_status": "observed_only_unknown",
            "hours": [
                {"hour": hour, "label": f"{hour:02d}:00", "expense": _decimal_string(v["expense"]) if v["expense_count"] else None,
                 "clicks": v["clicks"] if v["clicks_count"] else None, "observed_store_count": v["store_count"],
                 "matched_sales_amount": _decimal_string(v["matched_sales"]) if v["expense_count"] and v["sales_complete"] else None}
                for hour, v in sorted(by_hour.items())
            ],
        }


class RealtimeBoardView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        import os
        if os.getenv("BOARD_AVAILABILITY_ENABLED", "0") == "1" and (request.query_params.get("defer_inventory") == "1" or request.query_params.get("inventory_only") == "1"):
            from .board_availability import snapshot_payload, BoardTemporarilyUnavailable
            from apps.common.responses import error_response
            try:
                payload = snapshot_payload(request)
                if payload.get("availability", {}).get("state") == "warming":
                    response = error_response("BOARD_WARMING", "数据正在准备，请稍候自动更新。", payload, status=202)
                    response["Retry-After"] = str(payload["availability"]["retry_after"])
                    response["Cache-Control"] = "no-store"
                    return response
                return success_response(payload)
            except BoardTemporarilyUnavailable as exc:
                return error_response("BOARD_UPDATE_UNAVAILABLE", str(exc.detail), {"availability": {"scope_version": getattr(request, "_board_scope_version", None)}}, status=503)
        return success_response(realtime_board_payload(request))
