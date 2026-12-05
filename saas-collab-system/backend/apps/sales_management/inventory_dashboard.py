"""Read-only inventory dashboard aggregates over the permission-scoped snapshot."""
from datetime import datetime, time, timezone as datetime_timezone

from django.utils import timezone
from django.db.models import DateField, Func, DecimalField, ExpressionWrapper, Case, Count, F, Max, OuterRef, Q, Subquery, Sum, Value, When, Window
from django.db.models.functions import Coalesce, TruncDate
from django.db.models.functions import RowNumber
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError

from apps.sales_management.views import _inventory_latest, _inventory_source
from apps.permissions.api_permissions import IsInternalUser
from apps.common.responses import success_response
from apps.products.models import ProductCostVersion


UNSUPPORTED = {"supported": False, "reason": "当前库存快照没有可验证的该业务口径或关联数据。"}


def _optional_status():
    return {"status": "unsupported", **UNSUPPORTED}


def _cost_summary(latest, actor=None):
    now = timezone.now()
    versions = ProductCostVersion.objects.filter(
        tenant_id=OuterRef("tenant_id"), sku_id=OuterRef("internal_sku_id"),
        status=ProductCostVersion.Status.CONFIRMED, effective_from__lte=now,
    ).filter(Q(effective_to__isnull=True) | Q(effective_to__gt=now)).filter(
        Q(warehouse_id=OuterRef("warehouse_id")) | Q(warehouse__isnull=True)
    ).annotate(_cost_scope=Case(When(warehouse_id=OuterRef("warehouse_id"), then=Value(0)), default=Value(1)))\
        .order_by("_cost_scope", "-effective_from", "-version_no")
    rows = latest.annotate(
        _cost=Subquery(versions.values("confirmed_cost")[:1]),
        _system_cost=Subquery(versions.values("system_cost")[:1]),
        _currency=Subquery(versions.values("currency")[:1]),
    ).annotate(_unit_cost=Coalesce("_cost", "_system_cost"))
    total = rows.count()
    known_rows = rows.filter(_unit_cost__isnull=False).exclude(_currency__isnull=True).exclude(_currency="")
    known = known_rows.count()
    groups = known_rows.order_by().values("_currency").annotate(
        value=Sum(ExpressionWrapper(F("on_hand_qty") * F("_unit_cost"), output_field=DecimalField(max_digits=30, decimal_places=4))),
        sku_count=Count("pk"))
    warehouse_groups = known_rows.order_by().values("warehouse_id", "warehouse__name", "_currency").annotate(
        value=Sum(ExpressionWrapper(F("on_hand_qty") * F("_unit_cost"), output_field=DecimalField(max_digits=30, decimal_places=4))),
        sku_count=Count("pk"))
    return {"status": "available" if known == total else "partial",
            "basis": "当前有效确认成本 × 在库实物；各币种独立展示",
            "unpriced_rows": total - known,
            "by_warehouse": [{"warehouse_id": r["warehouse_id"], "warehouse_name": r["warehouse__name"], "currency": r["_currency"], "value": str(r["value"]), "sku_count": r["sku_count"]} for r in warehouse_groups],
            "by_currency": [{"currency": r["_currency"], "value": str(r["value"]), "sku_count": r["sku_count"]} for r in groups],
            "coverage": {"known_sku_count": known, "sku_count": total, "ratio": known / total if total else None}}


def _original_get(request, view, params):
    from rest_framework.test import APIRequestFactory, force_authenticate
    raw = APIRequestFactory().get("/", params)
    force_authenticate(raw, user=request.user)
    from rest_framework.exceptions import APIException
    try:
        # Only this local read-only API class bypasses original business gates.
        response = view(raw)
    except APIException as exc:
        return {"status": "forbidden" if exc.status_code == 403 else "unavailable", "http_status": exc.status_code, "detail": str(exc.detail)}
    if response.status_code >= 400:
        return {"status": "forbidden" if response.status_code == 403 else "unavailable", "http_status": response.status_code, "detail": response.data}
    return response.data.get("data", response.data)


def _country_sections(request):
    from apps.alerts.warning_api import warning_list
    from apps.supply_chain.daily_replenishment import DailyLatest
    from apps.commerce.country_decisions import countries_for
    alerts, replenishment = [], []
    from rest_framework.exceptions import APIException
    try:
        countries = list(countries_for(request.user))
    except APIException as exc:
        state = {"status": "forbidden" if exc.status_code == 403 else "unavailable", "scope": "country", "detail": str(exc.detail)}
        return [state], [state]
    for country in countries:
        code = request.query_params.get("site_code") or request.query_params.get("country")
        if code and country.country_code.casefold() != str(code).casefold():
            continue
        params = {"country_id": country.pk}
        alert = _original_get(request, warning_list, params)
        daily = _original_get(request, DailyLatest.as_view(), params)
        alert["source_status"] = alert.get("status")
        if alert.get("status") == "ready":
            alert["status"] = "available"
        alert["results"] = [{k: row.get(k) for k in ("spu_id", "spu_code", "product_name", "first_shortage_date", "maximum_shortage_quantity", "warnings")} for row in alert.get("results", [])[:20]]
        daily["source_status"] = daily.get("status")
        if daily.get("status") == "completed":
            daily["status"] = "available"
        alerts.append({**alert, "country_id": country.pk, "country_code":country.country_code,"country_name":country.name,"scope": "country", "status": alert.get("status", "available")})
        replenishment.append({**daily, "country_id": country.pk, "country_code":country.country_code,"country_name":country.name,"scope": "country", "status": daily.get("status", "available")})
    return alerts, replenishment


def _movements(request):
    from datetime import timedelta, date
    from zoneinfo import ZoneInfo
    from django.db.models import Exists
    from apps.permissions.services import check_user_permission
    from apps.supply_chain.wms_reconciliation import _eligible_wms, _wms_access
    from apps.supply_chain.inbound_movements import COUNTRY_ZONES, _local_day_bounds
    from apps.sales_management.warehouse_order_models import WarehouseOutboundLine
    from apps.sales_management.scopes import filter_inventory_queryset
    try:
        end = date.fromisoformat(request.query_params.get("end_date") or timezone.localdate().isoformat())
        start = date.fromisoformat(request.query_params.get("start_date") or (end - timedelta(days=13)).isoformat())
        if not (1900 <= start.year <= 9998 and 1900 <= end.year <= 9998) or not 0 <= (end-start).days <= 30:
            raise ValueError()
    except ValueError:
        raise ValidationError({"start_date": "日期范围必须为1至31天。"})
    source = WarehouseOutboundLine.objects.filter(tenant_id=request.user.tenant_id, warehouse__tenant_id=request.user.tenant_id, lookup__order__tenant_id=request.user.tenant_id)
    duplicates = source.filter(warehouse_id=OuterRef("warehouse_id"), document_key=OuterRef("document_key")).exclude(lookup_id=OuterRef("lookup_id"))
    outbound = filter_inventory_queryset(request.user, "sales_management.view", source, outbound=True).filter(~Exists(duplicates))
    inbound = _eligible_wms(_wms_access(request.user)).filter(received_at_utc__isnull=False, received_quantity__gt=0)
    days = {}
    site = request.query_params.get("site_code") or request.query_params.get("country")
    for country, zone in COUNTRY_ZONES.items():
        if site and country.casefold() != str(site).casefold():
            continue
        for rows, field, quantity, direction in ((inbound,"received_at_utc","received_quantity","inbound"),(outbound,"shipped_at","quantity","outbound")):
            rows = rows.filter(site_code__iexact=country, **{field+"__gte": _local_day_bounds(start,ZoneInfo(zone))[0],field+"__lt": _local_day_bounds(end,ZoneInfo(zone))[1]})
            if request.query_params.get("warehouse_id"):
                rows = rows.filter(warehouse_id=request.query_params["warehouse_id"])
            grouped = rows.order_by().annotate(day=Func(F(field), function="DATE", template="DATE(DATE_ADD(%(expressions)s, INTERVAL " + ("7" if country == "TH" else "8") + " HOUR))", output_field=DateField())).values("day").annotate(quantity=Sum(quantity))
            for row in grouped:
                day = row["day"].isoformat()
                days.setdefault(day,{"date": day,"inbound":0,"outbound":0})[direction] += row["quantity"] or 0
    items = [days[k] for k in sorted(days)]
    return {"status": "available" if items else "empty", "scope": "country_and_warehouse", "category_supported": False,"start_date":start.isoformat(),"end_date":end.isoformat(),"items":items,"totals":{k:sum(r[k] for r in items) for k in ("inbound","outbound")}}


def _build_dashboard(request, permission_code="sales_management.view"):
    """Build dashboard sections from the existing, permission-filtered snapshot."""
    params = request.query_params
    site = params.get("site_code") or params.get("country")
    warehouse = params.get("warehouse_id")
    category = params.get("category_id")
    if category:
        try:
            category = int(category)
            if category <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError({"category_id": "分类 ID 必须为正整数。"}) from None
    if warehouse:
        try:
            warehouse = int(warehouse)
            if warehouse <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError({"warehouse_id": "仓库 ID 必须为正整数。"}) from None

    source = _inventory_source(request, permission_code)
    options_source = source
    options_latest = _inventory_latest(options_source) if not site and not warehouse else None
    if site:
        source = source.filter(site_code__iexact=site)
    if warehouse:
        source = source.filter(warehouse_id=warehouse)
    include_virtual = str(params.get("include_virtual", "false")).lower()
    if include_virtual not in ("true", "false"):
        raise ValidationError({"include_virtual": "include_virtual 必须为 true 或 false。"})
    latest = options_latest if options_latest is not None else _inventory_latest(source)
    if site:
        latest = latest.filter(site_code__iexact=site)
    if warehouse:
        latest = latest.filter(warehouse_id=warehouse)
    if category:
        latest = latest.filter(internal_sku__spu__category_node_id=category)
    if include_virtual == "false":
        latest = latest.exclude(internal_sku__inventory_type="virtual")
    out = Q(available_qty__lte=0)
    low = Q(available_qty__gt=0, available_qty__lte=5, reserved_qty__lte=F("available_qty"))
    locked = Q(available_qty__gt=0, reserved_qty__gt=F("available_qty"))
    unmapped = Q(internal_sku__isnull=True)
    agg = latest.aggregate(
        rows=Count("pk"), on_hand=Coalesce(Sum("on_hand_qty"), 0),
        available=Coalesce(Sum("available_qty"), 0), reserved=Coalesce(Sum("reserved_qty"), 0),
        in_transit=Coalesce(Sum("in_transit_qty"), 0), refreshed_at=Max("snapshot_at_utc"),
        out=Count("pk", filter=out), low=Count("pk", filter=low),
        locked=Count("pk", filter=locked), unmapped=Count("pk", filter=unmapped),
        defective=Coalesce(Sum("defective_qty"), 0), pending_putaway=Coalesce(Sum("pending_putaway_qty"), 0),
    )
    warehouses = list(latest.values("warehouse_id", "warehouse__name", "warehouse__code").annotate(
        sku_count=Count("pk"), on_hand=Coalesce(Sum("on_hand_qty"), 0),
        available=Coalesce(Sum("available_qty"), 0), reserved=Coalesce(Sum("reserved_qty"), 0),
        in_transit=Coalesce(Sum("in_transit_qty"), 0), refreshed_at=Max("snapshot_at_utc"),
    ).order_by("warehouse__code", "warehouse_id"))

    if options_latest is None:
        observed = list(source.annotate(day=TruncDate("snapshot_at_utc", tzinfo=datetime_timezone.utc)).values_list("day", flat=True).distinct().order_by("-day")[:14])
    else:
        observed = []
        seek = source
        for _ in range(14):
            stamp = seek.order_by("-snapshot_at_utc").values_list("snapshot_at_utc", flat=True).first()
            if stamp is None:
                break
            day = stamp.astimezone(datetime_timezone.utc).date()
            observed.append(day)
            boundary = datetime.combine(day, time.min, tzinfo=datetime_timezone.utc)
            seek = source.filter(snapshot_at_utc__lt=boundary)
    trend = []
    if observed:
        lower = datetime.combine(observed[-1], time.min, tzinfo=datetime_timezone.utc)
        daily = _inventory_latest(source.filter(snapshot_at_utc__gte=lower), daily=True)
        if category:
            daily = daily.filter(internal_sku__spu__category_node_id=category)
        if include_virtual == "false":
            daily = daily.exclude(internal_sku__inventory_type="virtual")
        trend = list(daily.order_by().annotate(day=TruncDate("snapshot_at_utc", tzinfo=datetime_timezone.utc)).values("day").annotate(on_hand=Coalesce(Sum("on_hand_qty"), 0),
                    available=Coalesce(Sum("available_qty"), 0), reserved=Coalesce(Sum("reserved_qty"), 0)).order_by("day"))

    coverage = {"known_sku_count": agg["rows"] - agg["unmapped"], "sku_count": agg["rows"],
                "ratio": (agg["rows"] - agg["unmapped"]) / agg["rows"] if agg["rows"] else None}
    from apps.permissions.services import check_user_permission
    alerts, replenishment = _country_sections(request)
    from apps.commerce.country_decisions import countries_for
    focus_rows = latest.filter(unmapped | out | low | locked)
    focus_total = focus_rows.count()
    focus = list(focus_rows.order_by("available_qty", "pk").values("pk", "site_code", "warehouse_id", "source_sku", "internal_sku_id", "available_qty", "reserved_qty", "on_hand_qty")[:20])
    from apps.sales_management.inventory_dashboard_dimensions import persisted_drilldown
    drilldown = persisted_drilldown(request.user.tenant_id, latest, alerts, replenishment)
    result = {
        "drilldown": drilldown,
        "focus": focus, "focus_total": focus_total,
        "options": {"countries": [{"code": code, "name": code} for code in (options_latest if options_latest is not None else options_source).order_by().values_list("site_code", flat=True).distinct()],
                    "warehouses": [{"id": w["warehouse_id"], "name": w["warehouse__name"], "code": w["warehouse__code"]} for w in (options_latest if options_latest is not None else _inventory_latest(options_source.filter(site_code__iexact=site) if site else options_source)).order_by().values("warehouse_id", "warehouse__name", "warehouse__code").distinct()],
                    "categories": list((options_latest if options_latest is not None else _inventory_latest(source)).exclude(internal_sku__spu__category_node__isnull=True).order_by().values("internal_sku__spu__category_node_id", "internal_sku__spu__category_node__name").distinct())},
        "filters": {"site_code": {"supported": True, "value": site},
                    "warehouse_id": {"supported": True, "value": warehouse},
                    "category_id": {"supported": True, "value": category, "scope": "mapped SKU category; unmapped rows are excluded when selected"},
                    "include_virtual": {"supported": True, "value": include_virtual}},
        "snapshot": {"refreshed_at": agg["refreshed_at"], "row_count": agg["rows"]},
        "totals": {key: agg[key] for key in ("on_hand", "available", "reserved", "in_transit", "defective", "pending_putaway")},
        "risk_counts": {key: agg[key] for key in ("out", "low", "locked", "unmapped")},
        "mapping_coverage": coverage,
        "warehouses": warehouses,
        "trend": [{"date": row["day"].isoformat(), **{k: row[k] for k in ("on_hand", "available", "reserved")}} for row in trend],
        "cost": _cost_summary(latest, request.user),
        "alerts": {"status": "available", "scope": "country", "items": alerts},
        "replenishment": {"status": "available", "scope": "country", "items": replenishment},
        "movement_trend": _movements(request),
        "data_quality": {"status": "available", "unmapped_sku_count": agg["unmapped"],
                         "defective_qty": agg["defective"], "pending_putaway_qty": agg["pending_putaway"]},
    }
    return result




def _validate_dimensions(actor, params):
    from apps.masterdata.models import WarehouseMaster, CountrySiteMaster
    from .inventory_dashboard_access import visible_inventory_snapshots
    from apps.permissions.models import DataScope
    from apps.permissions.services import get_permission_data_scopes
    visible = visible_inventory_snapshots(actor)
    unrestricted = actor.is_superuser or any(s['scope_type'] == DataScope.ScopeType.ALL
        for s in get_permission_data_scopes(actor, 'sales_management.view', resource_code='commerce.inventory'))
    country = str(params.get("site_code") or params.get("country") or "").strip().upper()
    aliases = [str(params.get(k) or "").strip().upper() for k in ("site_code", "country")]
    if all(aliases) and aliases[0] != aliases[1]:
        raise ValidationError({"country": "国家与站点筛选不一致。"})
    country_visible = (CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id, country_code__iexact=country).exists()
        if unrestricted else visible.filter(site_code__iexact=country).exists()) if country else True
    if not country_visible:
        raise ValidationError({"site_code": "国家不存在或不在当前可见范围。"})
    warehouse = params.get("warehouse_id")
    if warehouse:
        try:
            warehouses = WarehouseMaster.objects.filter(pk=int(warehouse), tenant_id=actor.tenant_id)
            if not unrestricted: warehouses = warehouses.filter(pk__in=visible.order_by().values('warehouse_id'))
            item = warehouses.first()
        except (TypeError, ValueError):
            item = None
        if item is None:
            raise ValidationError({"warehouse_id": "仓库不存在或不在当前可见范围。"})
        if country and (item.country_code or "").strip().upper() != country:
            raise ValidationError({"warehouse_id": "仓库与所选国家不一致。"})
    if params.get("store_id"):
        raise ValidationError({"platform": "国家共享库存暂不支持平台或店铺过滤，请清除该条件；平台库存不能重复累加。"})



_DASHBOARD_SHARED_CACHE = None

def _dashboard_cache():
    """Dedicated Redis namespace; never changes global cache or queue settings."""
    global _DASHBOARD_SHARED_CACHE
    if _DASHBOARD_SHARED_CACHE is None:
        from django.conf import settings
        from django.core.cache.backends.redis import RedisCache
        url = getattr(settings, 'REDIS_URL', '')
        if not url:
            raise RuntimeError('Shared inventory dashboard cache is not configured')
        _DASHBOARD_SHARED_CACHE = RedisCache(url, {
            'KEY_PREFIX': 'inventory-dashboard-core-shared-v1',
            'TIMEOUT': 60,
            'OPTIONS': {'socket_connect_timeout': 1, 'socket_timeout': 1},
        })
    return _DASHBOARD_SHARED_CACHE

def _cached_core(projected):
    """Bounded freshness: 60 seconds from computation start; no source watermark claim."""
    import copy, hashlib, json, time as clock
    from datetime import timedelta
    try:
        cache = _dashboard_cache()
    except Exception:
        from django.core.cache import cache
    params = projected.query_params
    key_data = [(str(k), params.getlist(k) if hasattr(params, 'getlist') else [str(params[k])]) for k in sorted(params) if k != 'force_refresh']
    key = 'inventory-dashboard-core-v2:' + hashlib.sha256(json.dumps([projected.user.tenant_id, key_data], sort_keys=True).encode()).hexdigest()
    refresh = str(params.get('force_refresh', 'false')).lower() == 'true'
    started = timezone.now()
    stored = None
    try:
        stored = cache.get(key)
        if not refresh and stored and stored['expires_at'] > started:
            result = copy.deepcopy(stored['data'])
            result['cache'] = dict(generated_at=stored['generated_at'].isoformat(), expires_at=stored['expires_at'].isoformat(), cache_hit=True, max_age_seconds=60)
            return result
    except Exception:
        pass
    locked = False
    try:
        locked = cache.add(key + ':lock', True, timeout=60)
        if not locked:
            if stored and stored['expires_at'] > started:
                result = copy.deepcopy(stored['data'])
                result['cache'] = dict(generated_at=stored['generated_at'].isoformat(), expires_at=stored['expires_at'].isoformat(), cache_hit=True, max_age_seconds=60)
                return result
            return {'processing': True, 'retry_after': 2, 'cache': {'cache_hit': False, 'max_age_seconds': 60}}
    except Exception:
        pass
    # The lease expires automatically. Never delete a lease that may have been
    # replaced after expiration; published cached results remain readable.
    result = _build_dashboard(projected)
    expires = started + timedelta(seconds=60)
    entry = dict(data=copy.deepcopy(result), generated_at=started, expires_at=expires)
    remaining = int((expires-timezone.now()).total_seconds())
    if remaining > 0:
        try:
            cache.set(key, entry, timeout=remaining)
        except Exception:
            pass
    result['cache'] = dict(generated_at=started.isoformat(), expires_at=expires.isoformat(), cache_hit=False, max_age_seconds=60)
    return result

@api_view(["GET"])
@permission_classes([IsInternalUser])
def dashboard(request):
    from types import SimpleNamespace
    from rest_framework.exceptions import PermissionDenied
    from apps.permissions.services import check_user_permission
    from .inventory_dashboard_access import resolve_inventory_access
    actor, fingerprint = resolve_inventory_access(request.user)
    from apps.permissions.services import get_user_permission_codes
    from apps.permissions.models import Permission
    if not actor.is_superuser and "menu.sales_management.inventory_workbench.view" not in get_user_permission_codes(actor, Permission.PermissionType.MENU):
        raise PermissionDenied("需要库存工作台菜单权限。")
    if not actor.tenant_id:
        raise PermissionDenied("当前用户未关联租户。")
    _validate_dimensions(actor, request.query_params)
    projected = SimpleNamespace(user=actor, query_params=request.query_params)
    section = request.query_params.get("section", "core")
    if section not in {"core", "platform", "capital", "all"}:
        raise ValidationError({"section":"请选择 core、platform 或 capital。"})
    if section == "core":
        from .inventory_dashboard_precomputed_api import read_workbench_core
        cached=read_workbench_core(projected,cache=_dashboard_cache())
        if cached is not None:return success_response(cached)
        return success_response({"processing": False, "precompute": {"status": "not_configured"}})
    result = {"filters": {}}
    if section == "all":
        from .inventory_dashboard_precomputed_api import read_workbench_core
        result.update(read_workbench_core(projected, cache=_dashboard_cache()) or {"precompute": {"status": "not_configured"}})
    from apps.sales_management.inventory_dashboard_dimensions import platform_operations
    params = request.query_params
    # Platform selection is intentionally isolated from shared-stock aggregates.
    inventory_request = SimpleNamespace(user=projected.user, query_params={})
    if section in {"platform", "all"}:
        shared_source = _inventory_source(inventory_request, "sales_management.view")
        if params.get('warehouse_id'): shared_source = shared_source.filter(warehouse_id=params['warehouse_id'])
        if params.get('category_id'): shared_source = shared_source.filter(internal_sku__spu__category_node_id=params['category_id'])
        if str(params.get('include_virtual', 'false')).lower() != 'true': shared_source = shared_source.exclude(internal_sku__inventory_type='virtual')
        shared = _inventory_latest(shared_source)
        result["platform_operations"] = platform_operations(actor.tenant_id, shared,
            platform=params.get("platform") or params.get("platform_id") or params.get("platform_type"),
            country=params.get("site_code") or params.get("country"),
            start=params.get("start_date"), end=params.get("end_date"), actor=actor)
    if section == "platform":
        return success_response(result)
    from apps.sales_management.inventory_capital_metrics import extra_capital
    from apps.masterdata.models import CountrySiteMaster
    history = _inventory_source(inventory_request, "sales_management.view")
    site = params.get("site_code") or params.get("country")
    if site: history = history.filter(site_code__iexact=site)
    if params.get("warehouse_id"): history = history.filter(warehouse_id=params["warehouse_id"])
    if params.get("category_id"): history = history.filter(internal_sku__spu__category_node_id=params["category_id"])
    if str(params.get("include_virtual", "false")).lower() != "true": history = history.exclude(internal_sku__inventory_type="virtual")
    latest = _inventory_latest(history)
    countries = CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id)
    if site: countries = countries.filter(country_code__iexact=site)
    result["capital_metrics"] = extra_capital(projected.user, params, latest, list(countries.values_list("pk", flat=True)), source=history)
    result["filters"]["platform"] = {"supported": True, "scope": "platform_sales", "value": params.get("platform") or params.get("platform_id") or params.get("platform_type")}
    return success_response(result)


dashboard.cls.read_permission_code = "menu.sales_management.inventory_workbench.view"
