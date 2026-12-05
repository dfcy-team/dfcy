"""Workbench-only cost facts; procurement endpoints keep their own action gates."""
from django.db.models import Exists, F, OuterRef, Q
from apps.permissions.models import DataScope
from apps.permissions.services import get_permission_data_scopes


def current_cost_entries(actor):
    from apps.supply_chain.models import CostEntry, CostVersion, DispatchAllocation
    from apps.masterdata.models import CountrySiteMaster
    from .inventory_dashboard_access import resolve_inventory_access
    actor, _ = resolve_inventory_access(actor)
    # Same current-owner predicates as cost_ledger.entries_for, without calling
    # its procurement admission function or impersonating a procurement user.
    newer = CostVersion.objects.filter(tenant_id=OuterRef('tenant_id'),
        sequence__gt=OuterRef('cost_version__sequence')).filter(
        Q(batch__isnull=False, batch_id=OuterRef('cost_version__batch_id')) |
        Q(shipment__isnull=False, shipment_id=OuterRef('cost_version__shipment_id')))
    active = DispatchAllocation.objects.filter(shipment_line_id=OuterRef('shipment_line_id'),
        membership__active_guard=True, membership__batch__status='active')
    same_batch = active.filter(membership__batch_id=OuterRef('cost_version__batch_id'))
    rows = CostEntry.objects.filter(tenant_id=actor.tenant_id,
        cost_version__tenant_id=actor.tenant_id, shipment_line__tenant_id=actor.tenant_id,
        shipment_line__shipment__tenant_id=actor.tenant_id).annotate(
        has_newer=Exists(newer), has_active_batch=Exists(active), in_owner_batch=Exists(same_batch))
    rows = rows.filter(has_newer=False).filter(
        Q(cost_version__batch__status='active', cost_version__batch__tenant_id=actor.tenant_id, in_owner_batch=True) |
        Q(cost_version__shipment__status='submitted', cost_version__shipment__tenant_id=actor.tenant_id,
          cost_version__shipment_id=F('shipment_line__shipment_id'), has_active_batch=False))
    rows = rows.select_related('cost_version__batch', 'cost_version__shipment',
        'shipment_line__sku', 'shipment_line__purchase_line__order__country',
        'shipment_line__shipment__order__country', 'receipt_line__receipt__warehouse')
    scopes = get_permission_data_scopes(actor, 'sales_management.view', resource_code='commerce.inventory')
    if actor.is_superuser or any(s['scope_type'] == DataScope.ScopeType.ALL for s in scopes):
        return rows, False, True
    fields = {'regions': 'shipment_line__shipment__order__country__country_code',
        'site_ids': 'shipment_line__shipment__order__country_id',
        'sku_ids': 'shipment_line__sku_id', 'spu_ids': 'shipment_line__sku__spu_id'}
    predicate = Q(pk__in=[])
    omitted = False
    admitted = False
    for scope in scopes:
        config = scope.get('config') or {}
        if scope['scope_type'] != DataScope.ScopeType.CUSTOM or not isinstance(config, dict) or not config or set(config) - set(fields):
            omitted = True
            continue
        branch = Q()
        valid = True
        for key, values in config.items():
            if not isinstance(values, list) or not values:
                valid = False
                break
            if key != 'regions' and any(type(v) is not int or v <= 0 for v in values):
                valid = False
                break
            if key == 'regions' and any(not isinstance(v, str) or not v.strip() for v in values):
                valid = False
                break
            if key == 'site_ids' and set(CountrySiteMaster.objects.filter(tenant_id=actor.tenant_id,
                    pk__in=values).values_list('pk', flat=True)) != set(values):
                valid = False
                break
            branch &= Q(**{fields[key] + '__in': values})
        if valid:
            predicate |= branch
            admitted = True
        else: omitted = True
    return rows.filter(predicate), omitted, admitted
