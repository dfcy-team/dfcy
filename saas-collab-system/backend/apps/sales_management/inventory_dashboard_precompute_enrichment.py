"""Independent read enrichment and Redis cache; no HTTP inventory dashboard imports."""
from django.utils import timezone
from django.db.models import OuterRef,Func,F,Sum,DateField
from rest_framework.exceptions import ValidationError
_DASHBOARD_SHARED_CACHE=None
def _original_get(request, view, params):
    from rest_framework.test import APIRequestFactory, force_authenticate
    raw = APIRequestFactory().get("/", params)
    force_authenticate(raw, user=request.user)
    from rest_framework.exceptions import APIException
    try:
        # Preserve the real authenticated actor and the source view's own gates.
        response = view(raw)
    except APIException as exc:
        return {"status": "forbidden" if exc.status_code == 403 else "unavailable", "http_status": exc.status_code, "detail": str(exc.detail)}
    if response.status_code >= 400:
        return {"status": "forbidden" if response.status_code == 403 else "unavailable", "http_status": response.status_code, "detail": response.data}
    return response.data.get("data", response.data)

def _country_sections(request):
    from .inventory_dashboard_formal_cards import country_cards
    return country_cards(request.user, request.query_params)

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
    warehouse_ids=request.query_params.get('warehouse_ids')
    if warehouse_ids is not None:
        inbound=inbound.filter(warehouse_id__in=warehouse_ids)
        outbound=outbound.filter(warehouse_id__in=warehouse_ids)
    days = {}
    site = request.query_params.get("site_code") or request.query_params.get("country")
    for country, zone in COUNTRY_ZONES.items():
        if site and country.casefold() != str(site).casefold():
            continue
        for rows, field, quantity, direction in ((inbound,"received_at_utc","received_quantity","inbound"),(outbound,"shipped_at","quantity","outbound")):
            rows = rows.filter(site_code__iexact=country, **{field+"__gte": _local_day_bounds(start,ZoneInfo(zone))[0],field+"__lt": _local_day_bounds(end,ZoneInfo(zone))[1]})
            if request.query_params.get("warehouse_id"):
                rows = rows.filter(warehouse_id=request.query_params["warehouse_id"])
            from django.db import connection
            hours = "7" if country == "TH" else "8"
            template = ("DATE(%(expressions)s, '+" + hours + " hours')" if connection.vendor == "sqlite"
                        else "DATE(DATE_ADD(%(expressions)s, INTERVAL " + hours + " HOUR))")
            grouped = rows.order_by().annotate(day=Func(F(field), template=template, output_field=DateField())).values("day").annotate(quantity=Sum(quantity))
            for row in grouped:
                day = row["day"].isoformat()
                days.setdefault(day,{"date": day,"inbound":0,"outbound":0})[direction] += row["quantity"] or 0
    items = [days[k] for k in sorted(days)]
    return {"status": "available" if items else "empty", "scope": "country_and_warehouse", "category_supported": False,"start_date":start.isoformat(),"end_date":end.isoformat(),"items":items,"totals":{k:sum(r[k] for r in items) for k in ("inbound","outbound")}}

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
