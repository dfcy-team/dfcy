from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import pytest
from apps.sales_management import inventory_dashboard_precompute as core


def test_stale_scope_cannot_read_cache_or_claim_build_lock():
    cache = MagicMock()
    with patch("apps.sales_management.inventory_dashboard_access.resolve_inventory_access", return_value=(SimpleNamespace(pk=4), "b" * 64)):
        for operation in (core.build_core, core.read_core):
            with pytest.raises(ValueError, match="scope changed"):
                operation(cache=cache, tenant_id=2, actor_id=4, platform="jifeng_wms", warehouse_ids=[10], scope_fingerprint="a" * 64)
    cache.get.assert_not_called()
    cache.add.assert_not_called()


def test_result_id_of_another_actor_scope_is_rejected_before_cache_access():
    old, _ = core.scope_key(tenant_id=2, platform="jifeng_wms", warehouse_ids=[10], scope_fingerprint="a" * 64)
    cache = MagicMock()
    with patch("apps.sales_management.inventory_dashboard_access.resolve_inventory_access", return_value=(SimpleNamespace(pk=5), "b" * 64)):
        with pytest.raises(ValueError, match="Invalid result generation"):
            core.read_core(cache=cache, tenant_id=2, actor_id=5, platform="jifeng_wms", warehouse_ids=[10], scope_fingerprint="b" * 64, result_id=old + ":batches:other")
    cache.get.assert_not_called()


def test_missing_real_actor_is_rejected():
    with pytest.raises(ValueError, match="Real actor"):
        core._fresh_core_actor(2, None, "a" * 64)


@pytest.mark.django_db
@pytest.mark.parametrize('mapping_kind', ['store', 'site'])
def test_master_country_mapping_change_invalidates_same_warehouse_pinned_generation(mapping_kind):
    from django.core.cache.backends.locmem import LocMemCache
    from apps.masterdata.models import CountrySiteMaster
    from apps.permissions.models import Permission
    from apps.sales_management.inventory_dashboard_access import resolve_inventory_access, MENU
    from tests.test_sales_management import create_scope, user_for, grant
    tenant, _, store, warehouse = create_scope('mapping-'+mapping_kind)
    site = CountrySiteMaster.objects.create(tenant=tenant, code='mapping-ph', name='PH', country_code='PH')
    actor = user_for(tenant, 'mapping-'+mapping_kind)
    config = {'store_ids': [store.pk]} if mapping_kind == 'store' else {'site_ids': [site.pk]}
    grant(actor, MENU, 'custom', config)
    menu = Permission.objects.get(code=MENU)
    menu.permission_type = 'menu'
    menu.metadata = {'action_codes': ['sales_management.view'], 'status': 'active'}
    menu.save()
    _, before = resolve_inventory_access(actor)
    spec = dict(tenant_id=tenant.pk, actor_id=actor.pk, platform='jifeng_wms',
        warehouse_ids=[warehouse.pk], scope_fingerprint=before)
    key, _ = core.scope_key(**{k:v for k,v in spec.items() if k != 'actor_id'})
    cache = LocMemCache('mapping-'+mapping_kind, {})
    result_id = key+':batches:old:result:old'
    cache.set(result_id, {'private_old_country': 'PH'})
    obj = store if mapping_kind == 'store' else site
    obj.country_code = 'TH'
    obj.save(update_fields=['country_code'])
    _, after = resolve_inventory_access(actor)
    assert after != before
    assert cache.get(result_id) is not None
    with pytest.raises(ValueError, match='scope changed'):
        core.read_core(cache=cache, result_id=result_id, **spec)
