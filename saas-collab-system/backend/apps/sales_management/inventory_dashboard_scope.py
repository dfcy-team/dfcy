"""Fail-closed user data scopes for the inventory dashboard workbench.

Menu admission and data scope are separate. Callers must supply a freshly
resolved scope from the authenticated actor; this module never invents a
tenant-wide or service-user scope.
"""
import hashlib
import json


class InventoryDashboardScopeDenied(PermissionError):
    pass


def normalize_scope(*, tenant_id, user_id, membership_id, warehouse_ids,
                    country_codes, platforms, sku_ids=None, spu_ids=None,
                    store_ids=None, all_warehouses=False):
    """Normalize a resolver result. Empty dimensions mean no access, never ALL."""
    if any(type(v) is not int or v <= 0 for v in (tenant_id, user_id, membership_id)):
        raise InventoryDashboardScopeDenied("Invalid actor identity")
    def ints(values):
        vals = sorted(set(values or []))
        if any(type(v) is not int or v <= 0 for v in vals):
            raise InventoryDashboardScopeDenied("Invalid scope identifiers")
        return vals
    spec = {
        "tenant_id": tenant_id, "user_id": user_id, "membership_id": membership_id,
        "warehouse_ids": ints(warehouse_ids),
        "country_codes": sorted({str(v).strip().upper() for v in country_codes or [] if str(v).strip()}),
        "platforms": sorted({str(v).strip().casefold() for v in platforms or [] if str(v).strip()}),
        "sku_ids": ints(sku_ids), "spu_ids": ints(spu_ids), "store_ids": ints(store_ids),
        "all_warehouses": bool(all_warehouses),
    }
    if not spec["warehouse_ids"] or not spec["country_codes"] or not spec["platforms"]:
        raise InventoryDashboardScopeDenied("No complete inventory data scope")
    return spec


def scope_fingerprint(scope):
    return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def assert_actor_scope(scope, *, tenant_id, user_id, membership_id):
    if (scope.get("tenant_id"), scope.get("user_id"), scope.get("membership_id")) != (tenant_id, user_id, membership_id):
        raise InventoryDashboardScopeDenied("Actor scope changed")
    return scope_fingerprint(scope)


def filter_inventory_rows(queryset, scope, *, warehouse_field="warehouse_id", country_field="site_code", platform_field="platform", sku_field="internal_sku_id", spu_field="internal_sku__spu_id", store_field=None):
    """Apply every supported dimension conjunctively; unsupported store scope fails closed."""
    if scope.get("store_ids") and not store_field:
        raise InventoryDashboardScopeDenied("Store scope unsupported by this source")
    queryset = queryset.filter(**{f"{warehouse_field}__in": scope["warehouse_ids"]})
    queryset = queryset.filter(**{f"{country_field}__in": scope["country_codes"]})
    queryset = queryset.filter(**{f"{platform_field}__in": scope["platforms"]})
    if scope.get("sku_ids"): queryset = queryset.filter(**{f"{sku_field}__in": scope["sku_ids"]})
    if scope.get("spu_ids"): queryset = queryset.filter(**{f"{spu_field}__in": scope["spu_ids"]})
    if scope.get("store_ids"): queryset = queryset.filter(**{f"{store_field}__in": scope["store_ids"]})
    return queryset
