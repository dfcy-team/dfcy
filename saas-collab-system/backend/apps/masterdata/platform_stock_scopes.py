from django.db.models import Q, OuterRef, Subquery
from apps.masterdata.models import CountrySiteMaster
from apps.permissions.models import DataScope
from apps.permissions.services import get_permission_data_scopes


def scoped_platform_stock(user, queryset, *, warehouses=False):
    """Apply inventory permissions without widening a store scope to an entire country."""
    scopes = get_permission_data_scopes(user, "sales_management.view", resource_code="commerce.inventory")
    if user.is_superuser or any(scope["scope_type"] == DataScope.ScopeType.ALL for scope in scopes):
        return queryset
    if warehouses:
        from apps.commerce.models import PlatformStockBatch, PlatformRegionalStock
        latest = PlatformStockBatch.objects.filter(warehouse_id=OuterRef("pk"), is_published=True).order_by("-snapshot_at_utc", "-id").values("pk")[:1]
        queryset = queryset.annotate(_latest_stock_batch=Subquery(latest))
    prefix = "" if warehouses else "batch__warehouse__"
    fields = {"warehouse_ids": prefix + ("pk" if warehouses else "id"),
        "store_ids": prefix + "owner_store_id", "platforms": prefix + "owner_store__platform__platform_type",
        "regions": prefix + "country_code",
        "sku_ids": "platformstockbatch__rows__internal_sku_id" if warehouses else "internal_sku_id",
        "spu_ids": "platformstockbatch__rows__internal_sku__spu_id" if warehouses else "internal_sku__spu_id"}
    allowed = Q(pk__in=[])
    for scope in scopes:
        config = scope.get("config") or {}
        if scope["scope_type"] != DataScope.ScopeType.CUSTOM or set(config) - (set(fields) | {"site_ids"}):
            continue
        branch = Q()
        constrained = False
        valid = True
        stock_predicate = Q()
        stock_constrained = False
        for key, field in fields.items():
            if key not in config:
                continue
            values = config[key]
            numeric = key.endswith("_ids")
            if not isinstance(values, list) or not values:
                valid = False
                break
            if numeric and any(type(value) is not int or value <= 0 for value in values):
                valid = False
                break
            if not numeric and any(not isinstance(value, str) or not value for value in values):
                valid = False
                break
            if warehouses and key in {"sku_ids", "spu_ids"}:
                row_field = "internal_sku_id" if key == "sku_ids" else "internal_sku__spu_id"
                stock_predicate &= Q(**{row_field + "__in": values})
                stock_constrained = True
            else:
                branch &= Q(**{field + "__in": values})
            constrained = True
        if "site_ids" in config:
            ids = config["site_ids"]
            if not isinstance(ids, list) or not ids or any(type(value) is not int or value <= 0 for value in ids):
                continue
            sites = list(CountrySiteMaster.objects.filter(tenant_id=user.tenant_id, pk__in=ids).values_list("pk", "country_code"))
            if {pk for pk, _ in sites} != set(ids):
                continue
            branch &= Q(**{prefix + "country_code__in": [code for _, code in sites]})
            constrained = True
        if valid and constrained:
            if stock_constrained:
                matching_batches = PlatformRegionalStock.objects.filter(stock_predicate).values("batch_id")
                branch &= Q(_latest_stock_batch__in=Subquery(matching_batches))
            allowed |= branch
    return queryset.filter(allowed).distinct()
