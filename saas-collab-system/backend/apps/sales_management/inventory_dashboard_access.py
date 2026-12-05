"""Fresh menu admission and native inventory scope predicates for dashboard reads."""
import hashlib
import json
from django.contrib.auth import get_user_model
from django.db.models import Subquery
from rest_framework.exceptions import PermissionDenied
from apps.commerce.models import InventorySnapshot
from apps.permissions.models import Permission
from apps.permissions.services import check_user_permission, get_permission_data_scopes, get_user_permission_codes
from .scopes import filter_inventory_queryset

MENU = "menu.sales_management.inventory_workbench.view"
READ_SCOPE = "sales_management.view"


def _resolved_scope_mappings(actor, grants):
    """Bind mutable master-data identities actually used by native predicates."""
    from apps.masterdata.models import CountrySiteMaster
    from .scopes import _stores_for_config
    result = []
    for grant in grants:
        if grant.get('scope_type') != 'custom': continue
        config = grant.get('config') or {}
        if not isinstance(config, dict): continue
        mapping = dict(role_id=grant.get('role_id'), resource_code=grant.get('resource_code'))
        if config.get('store_ids') or config.get('regions'):
            mapping['stores'] = list(_stores_for_config(actor, config).order_by('pk').values(
                'pk', 'code', 'country_code', 'platform_id'))
        site_ids = config.get('site_ids')
        if isinstance(site_ids, list) and site_ids and all(type(pk) is int and pk > 0 for pk in site_ids):
            mapping['sites'] = list(CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id,
                pk__in=site_ids).order_by('pk').values('pk', 'country_code'))
        if 'stores' in mapping or 'sites' in mapping: result.append(mapping)
    return sorted(result, key=lambda value: json.dumps(value, sort_keys=True, default=str))


def resolve_inventory_access(actor):
    # Re-read active membership identity; never trust a cached service-user projection.
    current = get_user_model().objects.filter(pk=actor.pk, tenant_id=actor.tenant_id,
        is_active=True, user_type="internal").first()
    if current is None or (not current.is_superuser and MENU not in get_user_permission_codes(
            current, Permission.PermissionType.MENU)):
        raise PermissionDenied("无库存工作台菜单权限。")
    # The existing resolver includes menu-implied view roles, without requiring
    # a separate action grant. Keep whole OR branches: flattening their dimension
    # lists could accidentally allow unauthorized warehouse/country combinations.
    grants = get_permission_data_scopes(current, READ_SCOPE, resource_code="commerce.inventory")
    canonical = sorted((dict(scope_type=g["scope_type"], config=g.get("config") or {},
        role_id=g.get("role_id"), resource_code=g.get("resource_code")) for g in grants),
        key=lambda value: json.dumps(value, sort_keys=True, default=str))
    identity = dict(tenant_id=current.tenant_id, user_id=current.pk,
        active=current.is_active, superuser=current.is_superuser,
        updated_at=current.updated_at.isoformat(), grants=canonical,
        resolved_mappings=_resolved_scope_mappings(current, grants))
    # Formal-card adapters currently consult these independent source grants.
    # Their revocation must invalidate even a pinned result generation. This
    # records authorization state; it neither grants nor requires these actions
    # for workbench menu admission.
    dependencies = (
        ('sales_management.view', 'sales_management.sales'),
        ('alerts.view', None),
        ('sales_management.skus.view', 'sales_management.sales'),
        ('sales_management.supply_summary.view', 'sales_management.supply_summary'),
        ('supply.v2.view', None),
        ('supply.v2.manage', None),
        ('sales_management.operating_orders.manage', None),
    )
    identity['source_authorization'] = [dict(code=code, resource=resource,
        allowed=check_user_permission(current, code),
        grants=sorted((dict(scope_type=g['scope_type'], config=g.get('config') or {},
            role_id=g.get('role_id'), resource_code=g.get('resource_code'))
            for g in get_permission_data_scopes(current, code, resource_code=resource)),
            key=lambda value: json.dumps(value, sort_keys=True, default=str)))
        for code, resource in dependencies]
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True,
        separators=(",", ":"), default=str).encode()).hexdigest()
    return current, fingerprint


def visible_inventory_snapshots(actor, *, write_permission=None):
    rows = filter_inventory_queryset(actor, READ_SCOPE,
        InventorySnapshot.objects.filter(tenant_id=actor.tenant_id))
    if write_permission is not None:
        rows = filter_inventory_queryset(actor, write_permission, rows)
    return rows


def visible_published_rows(actor, rows):
    # Snapshot identity preserves all native data-scope predicates, including
    # conjunctions within a grant and disjunctions across independent grants.
    visible = visible_inventory_snapshots(actor).order_by().values("pk")
    return rows.filter(batch__tenant_id=actor.tenant_id,
        payload__source_snapshot_id__in=Subquery(visible))


def visible_lot_evidence(actor, queryset):
    from django.db.models import Exists, OuterRef
    visible = visible_inventory_snapshots(actor).filter(
        warehouse_id=OuterRef("warehouse_id"), internal_sku_id=OuterRef("internal_sku_id"))
    return queryset.filter(tenant_id=actor.tenant_id).filter(Exists(visible))


def visible_followups(actor, queryset):
    from django.db.models import Exists, OuterRef, Q
    from apps.permissions.models import DataScope
    snapshots = visible_inventory_snapshots(actor).filter(
        warehouse_id=OuterRef("warehouse_id"), site_code=OuterRef("site_code"))
    scopes = get_permission_data_scopes(actor, READ_SCOPE, resource_code="commerce.inventory")
    country_wide = actor.is_superuser or any(row["scope_type"] == DataScope.ScopeType.ALL for row in scopes)
    predicate = Q(Exists(snapshots))
    if country_wide:
        predicate |= Q(warehouse_id__isnull=True)
    return queryset.filter(tenant_id=actor.tenant_id).filter(predicate)
