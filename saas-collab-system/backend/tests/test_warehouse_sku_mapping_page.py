from datetime import timedelta
from unittest.mock import patch

import pytest

from apps.commerce.models import InventorySnapshot
from apps.integrations.models import (
    IntegrationAuditLog, MarketplaceProductMapping, MarketplaceStoreAuthorization,
    MarketplaceStoreMapping, PlatformIntegrationConfig, authorization_service_write,
    marketplace_identity_key, marketplace_store_binding_key, product_mapping_service_write,
    store_mapping_service_write,
)
from apps.listings.models import PlatformProductDetail
from apps.masterdata.models import PlatformMaster, StoreMaster, WarehouseMaster
from apps.permissions.models import DataScope, Permission, Role, RoleResourcePolicy, UserRole
from apps.products.models import ProductSKU, ProductSPU
from tests.test_inventory_auto_sku_links import inventory_link
from tests.test_sales_management import NOW, client_for, grant, user_for

pytestmark = pytest.mark.django_db
URL = '/api/internal/listings/warehouse-skus/'
EXPORT_URL = URL + 'export/'


@pytest.fixture(autouse=True)
def warehouse_mapping_permission_catalogue():
    # Keep this suite runnable with --nomigrations as well as seeded migrations.
    for code in ("integrations.product_mapping.view", "integrations.product_mapping.confirm", "listings.product_detail.view"):
        Permission.objects.get_or_create(code=code, defaults={"name": code, "module": code.split(".")[0], "action": code.rsplit(".", 1)[-1]})


def api_administrator(user):
    role, _ = Role.objects.get_or_create(tenant=user.tenant, code='integration_admin', defaults={'name': 'API administrator'})
    UserRole.objects.get_or_create(tenant=user.tenant, user=user, role=role)


def viewer(tenant, confirm=True, scope=None):
    user = user_for(tenant, f'warehouse-viewer-{tenant.id}-{confirm}-{bool(scope)}')
    for code in ['view'] + (['confirm'] if confirm else []):
        grant(user, 'integrations.product_mapping.' + code,
              DataScope.ScopeType.CUSTOM if scope else DataScope.ScopeType.ALL, scope)
    api_administrator(user)
    return client_for(user)


def inventory_policy_viewer(tenant, config, *, confirm=True):
    user = user_for(tenant, f'warehouse-inventory-policy-{tenant.id}')
    role = Role.objects.create(tenant=tenant, name='Warehouse inventory policy', code='warehouse-inventory-policy')
    role.permissions.add(Permission.objects.get(code='integrations.product_mapping.view'))
    if confirm:
        role.permissions.add(Permission.objects.get(code='integrations.product_mapping.confirm'))
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type=DataScope.ScopeType.ALL, config={})
    policy = RoleResourcePolicy.objects.create(
        tenant=tenant, role=role, resource_code='commerce.inventory',
        scope_type=DataScope.ScopeType.CUSTOM, config=config,
    )
    api_administrator(user)
    return client_for(user), policy


def test_list_is_readonly_and_latest_per_warehouse(inventory_link):
    tenant, warehouse, _, sku, ingest, history = inventory_link
    history('OLD-SKU', at=NOW - timedelta(days=1))
    row = ingest()
    client = viewer(tenant)
    before = IntegrationAuditLog.objects.count()
    data = client.get(URL).json()['data']
    assert data['count'] == 1
    assert data['results'][0]['id'] == row.id
    assert data['results'][0]['warehouse_name'] == warehouse.name
    assert client.get(URL, {'status': 'unmapped'}).json()['data']['count'] == 0
    info = client.get(f'{URL}{row.id}/mapping/').json()['data']
    assert info['suggested_sku_id'] == sku.id
    assert IntegrationAuditLog.objects.count() == before


def test_list_returns_total_with_page_and_only_visible_warehouse_options(inventory_link):
    tenant, warehouse, _, _, ingest, history = inventory_link
    history('OLD-SKU', at=NOW - timedelta(days=1))
    latest = ingest('OLD-SKU')
    another = ingest('UNKNOWN')
    client = viewer(tenant)

    first = client.get(URL, {'page': 1, 'page_size': 1}).json()['data']
    second = client.get(URL, {'page': 2, 'page_size': 1}).json()['data']
    assert first['count'] == second['count'] == 2
    assert {first['results'][0]['id'], second['results'][0]['id']} == {latest.id, another.id}
    assert first['next'] and 'page=2' in first['next'] and first['previous'] is None
    assert second['next'] is None and second['previous'] and 'page=1' in second['previous']
    assert first['warehouse_options'] == [{'value': warehouse.id, 'label': f'{warehouse.name}（{warehouse.code}）'}]
    assert client.get(URL, {'page': 3, 'page_size': 1}).status_code == 404

    hidden = viewer(tenant, scope={'warehouse_ids': [warehouse.id + 100]}).get(URL).json()['data']
    assert hidden['count'] == 0
    assert hidden['warehouse_options'] == []


def test_options_are_independent_of_ranking_and_keep_scope(inventory_link):
    tenant, warehouse, _, _, ingest, _ = inventory_link
    ingest()
    client = viewer(tenant)
    with patch('apps.listings.warehouse_sku_views._filtered_rows', side_effect=AssertionError('must not rank')):
        data = client.get(URL, {'options_only': 'true'}).json()['data']
        assert data == {'warehouse_options': [{'value': warehouse.id, 'label': f'{warehouse.name}（{warehouse.code}）'}]}
        assert viewer(tenant, scope={'warehouse_ids': [warehouse.id + 100]}).get(
            URL, {'options_only': 'true'}).json()['data']['warehouse_options'] == []
    with patch('apps.listings.warehouse_sku_views._warehouse_options', side_effect=AssertionError('must not query options')):
        assert client.get(URL, {'include_options': 'false'}).json()['data']['count'] == 1


def test_latest_precedes_mapping_search_and_inventory_scope(inventory_link):
    tenant, _, _, sku, _, history = inventory_link
    history('ALIAS', target=sku)
    latest = history('ALIAS', target=None, at=NOW)
    client = viewer(tenant)
    assert [r['id'] for r in client.get(URL).data['data']['results']] == [latest.id]
    for params in ({'status': 'mapped'}, {'search': sku.sku_code}, {'search': sku.legacy_sku_code}):
        assert client.get(URL, params).data['data']['count'] == 0
    scoped, _ = inventory_policy_viewer(tenant, {'sku_ids': [sku.id]})
    assert scoped.get(URL).data['data']['count'] == 0
    assert 'ALIAS' not in scoped.get(EXPORT_URL).content.decode('utf-8-sig')


@pytest.mark.parametrize('invalid_kind', ['foreign_sku', 'orphan_sku', 'foreign_run'])
def test_ineligible_newest_fact_does_not_hide_eligible_history(inventory_link, invalid_kind):
    from django.db import connection
    from tests.test_sales_management import create_scope, create_run
    tenant, _, run, sku, _, history = inventory_link
    old = history('ALIAS', target=sku)
    latest = history('ALIAS', target=sku, at=NOW)
    other_tenant, _, _, _ = create_scope('other-dot')
    if invalid_kind == 'foreign_run':
        other_run = create_run(other_tenant, 'inventory_snapshot', 'dot-other', platform='jifeng_wms')
        column, value = 'source_run_id', other_run.pk
    elif invalid_kind == 'foreign_sku':
        spu = ProductSPU.objects.create(tenant=other_tenant, spu_code='OTHER', product_name='Other')
        foreign = ProductSKU.objects.create(tenant=other_tenant, spu=spu, sku_code='FOREIGN')
        column, value = 'internal_sku_id', foreign.pk
    else:
        column, value = 'internal_sku_id', 99999999
    # Deliberately simulate legacy corruption; ordinary model writes reject it.
    with connection.constraint_checks_disabled():
        with connection.cursor() as cursor:
            cursor.execute(f'UPDATE inventory_snapshot SET {column} = %s WHERE id = %s', [value, latest.pk])
    try:
        data = viewer(tenant).get(URL).data['data']
        assert [r['id'] for r in data['results']] == [old.id]
    finally:
        with connection.cursor() as cursor:
            cursor.execute('UPDATE inventory_snapshot SET internal_sku_id = %s, source_run_id = %s WHERE id = %s', [sku.pk, run.pk, latest.pk])


def test_latest_warehouses_and_sites_remain_separate(inventory_link):
    from tests.test_sales_management import create_run
    tenant, warehouse, _, sku, _, history = inventory_link
    first = history('TIE', at=NOW - timedelta(days=1))
    second_run = create_run(tenant, 'inventory_snapshot', 'dot-tie', platform='jifeng_wms')
    latest = InventorySnapshot.objects.create(tenant=tenant, warehouse=warehouse, source_run=second_run,
        internal_sku=sku, site_code='PH', source_sku='TIE', snapshot_at_utc=NOW, on_hand_qty=20, payload_hash='c' * 64)
    other = WarehouseMaster.objects.create(tenant=tenant, code='DOT-MY', name='Other', country_code='MY', warehouse_type='third_party')
    site = InventorySnapshot.objects.create(tenant=tenant, warehouse=other, source_run=second_run,
        internal_sku=sku, site_code='MY', source_sku='TIE', snapshot_at_utc=NOW, on_hand_qty=30, payload_hash='d' * 64)
    client = viewer(tenant)
    data = client.get(URL).data['data']
    assert {r['id'] for r in data['results']} == {latest.pk, site.pk}
    assert first.pk not in {r['id'] for r in data['results']}
    assert [r['id'] for r in client.get(URL, {'warehouse_id': warehouse.pk}).data['data']['results']] == [latest.pk]


def test_export_uses_current_filters_and_chinese_headers(inventory_link):
    tenant, _, _, _, ingest, _ = inventory_link
    ingest('OLD-SKU')
    ingest('UNKNOWN')

    response = viewer(tenant).get(EXPORT_URL, {'status': 'mapped'})

    assert response.status_code == 200
    assert response['Content-Type'].startswith('text/csv')
    content = response.content.decode('utf-8-sig')
    assert '平台,店铺/仓库,仓库编码,来源 SKU' in content
    assert 'OLD-SKU' in content
    assert 'UNKNOWN' not in content


def test_confirm_updates_links_only_and_future_sync_inherits(inventory_link):
    tenant, _, _, sku, ingest, history = inventory_link
    old = history('ALIAS', target=None)
    row = ingest('ALIAS')
    client = viewer(tenant)
    url = f'{URL}{row.id}/mapping/'
    payload = {'sku_id': sku.id, 'expected_sku_ids': [], 'confirmed': True}
    result = client.patch(url, payload, format='json')
    assert result.status_code == 200, result.data
    assert result.data['data']['updated_count'] == 2
    old.refresh_from_db(); row.refresh_from_db()
    assert old.internal_sku_id == row.internal_sku_id == sku.id
    assert (row.on_hand_qty, row.available_qty, row.reserved_qty) == (10, 8, 2)
    assert IntegrationAuditLog.objects.filter(action='inventory_manual_sku_link').count() == 1
    # A replay with stale expectations is rejected, not applied again.
    assert client.patch(url, payload, format='json').status_code == 400
    payload['expected_sku_ids'] = [sku.id]
    assert client.patch(url, payload, format='json').data['data']['updated_count'] == 0
    future = ingest('ALIAS', seller_sku='DIFFERENT', snapshot_at_utc=NOW + timedelta(days=1))
    assert future.internal_sku_id == sku.id


def test_hualei_uses_shared_mapping_list_preview_export_and_confirmation(inventory_link):
    from tests.test_sales_management import create_scope

    tenant, warehouse, run, sku, ingest, history = inventory_link
    config = run.sync_job.integration_config
    config.platform = 'hualei_wms'
    config.save(update_fields=['platform'])
    row = ingest('KIT05-SKU', seller_sku='CUSTOM-SKU')
    old = history('KIT05-SKU', target=None)
    other_warehouse = WarehouseMaster.objects.create(
        tenant=tenant, code='KIT07', name='FBO', country_code='RU', warehouse_type='third_party')
    unrelated = InventorySnapshot.objects.create(
        tenant=tenant, warehouse=other_warehouse, source_run=run, site_code='RU',
        source_sku='KIT05-SKU', seller_sku='CUSTOM-SKU', snapshot_at_utc=NOW,
        on_hand_qty=3, payload_hash='c' * 64)

    client = viewer(tenant)
    before_audits = IntegrationAuditLog.objects.count()
    listed = client.get(URL, {'warehouse_id': warehouse.id}).data['data']
    assert listed['count'] == 1
    assert {option['value'] for option in listed['warehouse_options']} == {warehouse.id, other_warehouse.id}
    result = listed['results'][0]
    assert result['id'] == row.id
    assert result['provider'] == 'hualei_wms'
    assert result['source_sku'] == 'KIT05-SKU'
    assert result['seller_sku'] == 'CUSTOM-SKU'

    preview = client.get(f'{URL}{row.id}/mapping/').data['data']
    assert preview['rule'] == 'seller_sku_conflict'
    row.refresh_from_db()
    assert row.internal_sku_id is None
    assert IntegrationAuditLog.objects.count() == before_audits

    csv_text = client.get(EXPORT_URL).content.decode('utf-8-sig')
    assert '平台,店铺/仓库,仓库编码,来源 SKU,客户/卖家 SKU' in csv_text
    assert '华磊 WMS' in csv_text and 'KIT05-SKU,CUSTOM-SKU' in csv_text

    confirm_url = f'{URL}{row.id}/mapping/'
    confirmed = client.patch(confirm_url, {
        'sku_id': sku.id, 'expected_sku_ids': [], 'confirmed': True,
    }, format='json')
    assert confirmed.status_code == 200, confirmed.data
    assert confirmed.data['data']['updated_count'] == 2
    old.refresh_from_db(); row.refresh_from_db(); unrelated.refresh_from_db()
    assert old.internal_sku_id == row.internal_sku_id == sku.id
    assert unrelated.internal_sku_id is None
    assert IntegrationAuditLog.objects.filter(action='inventory_manual_sku_link').count() == 1
    future = ingest('KIT05-SKU', seller_sku='CUSTOM-SKU', snapshot_at_utc=NOW + timedelta(days=1))
    assert future.internal_sku_id == sku.id

    other_tenant, _, _, _ = create_scope('other-hualei-tenant')
    assert viewer(other_tenant).get(URL).data['data']['count'] == 0


def test_permissions_tenant_scope_and_confirmation(inventory_link):
    from tests.test_sales_management import create_scope
    tenant, warehouse, _, sku, ingest, _ = inventory_link
    row = ingest('UNKNOWN')
    url = f'{URL}{row.id}/mapping/'
    payload = {'sku_id': sku.id, 'expected_sku_ids': [], 'confirmed': True}
    assert viewer(tenant, confirm=False).patch(url, payload, format='json').status_code == 403
    other, _, _, _ = create_scope('other-warehouse-tenant')
    other_client = viewer(other)
    assert other_client.get(URL).data['data']['count'] == 0
    assert other_client.get(url).status_code == 404
    assert other_client.patch(url, payload, format='json').status_code == 404
    scoped = viewer(tenant, scope={'warehouse_ids': [warehouse.id + 100]})
    assert scoped.get(URL).data['data']['count'] == 0
    assert scoped.patch(url, payload, format='json').status_code == 404
    client = viewer(tenant)
    assert client.patch(url, {**payload, 'confirmed': 'true'}, format='json').status_code == 400
    assert client.patch(url, {**payload, 'sku_id': sku.id + 100}, format='json').status_code == 404


def test_platform_only_scope_cannot_read_warehouse_skus_but_separate_warehouse_role_can(inventory_link):
    tenant, warehouse, _, _, ingest, _ = inventory_link
    row = ingest('WAREHOUSE-SKU')
    platform = PlatformMaster.objects.get(tenant=tenant)
    store = StoreMaster.objects.get(tenant=tenant)
    detail = PlatformProductDetail.objects.create(
        tenant=tenant, platform=platform, store=store, platform_variant_id='shopee-detail',
    )
    user = user_for(tenant, 'mixed-platform-warehouse-viewer')
    permission = Permission.objects.get(code='integrations.product_mapping.view')

    def add_role(code, config):
        role = Role.objects.create(tenant=tenant, name=code, code=code)
        role.permissions.add(permission)
        UserRole.objects.create(tenant=tenant, user=user, role=role)
        DataScope.objects.create(
            tenant=tenant, role=role, scope_type=DataScope.ScopeType.CUSTOM, config=config,
        )
        return role

    # The numeric platform ID may happen to equal a warehouse ID.  It must
    # never be interpreted as a warehouse grant or silently dropped to ALL.
    platform_role = add_role('platform-mapping-view', {'platform_ids': [platform.id]})
    platform_role.permissions.add(Permission.objects.get(code='listings.product_detail.view'))
    client = client_for(user)
    assert client.get(URL).status_code == 403
    assert client.get(EXPORT_URL).status_code == 403

    api_administrator(user)
    assert client.get(URL).status_code == 403  # The platform-only business role still grants no inventory scope.
    add_role('warehouse-mapping-view', {'warehouse_ids': [warehouse.id]})
    response = client.get(URL)
    assert response.status_code == 200, response.data
    assert response.data['data']['count'] == 1
    assert response.data['data']['results'][0]['id'] == row.id
    assert client.get(f'{URL}{row.id}/mapping/').status_code == 200
    assert client.get(URL, {'warehouse_id': warehouse.id + 1}).data['data']['count'] == 0
    store_result = client.get('/api/internal/listings/product-details/')
    assert store_result.status_code == 200, store_result.data
    assert store_result.data['data']['count'] == 1
    assert store_result.data['data']['results'][0]['id'] == detail.id


@pytest.mark.parametrize('mode,visible_codes', [
    ('sku', {'SCOPE-PRIMARY'}),
    ('spu', {'SCOPE-PRIMARY', 'SCOPE-SAME-SPU'}),
    ('sku-and-spu', {'SCOPE-PRIMARY'}),
])
def test_inventory_sku_and_spu_policies_filter_page_export_and_mapping(inventory_link, mode, visible_codes):
    tenant, warehouse, _, sku, ingest, history = inventory_link
    same_spu = ProductSKU.objects.create(tenant=tenant, spu=sku.spu, sku_code='SCOPE-SKU-SAME')
    other_spu = ProductSPU.objects.create(tenant=tenant, spu_code='SCOPE-OTHER', product_name='Other')
    other_sku = ProductSKU.objects.create(tenant=tenant, spu=other_spu, sku_code='SCOPE-SKU-OTHER')
    rows = {
        'SCOPE-PRIMARY': history('SCOPE-PRIMARY', target=sku, at=NOW),
        'SCOPE-SAME-SPU': history('SCOPE-SAME-SPU', target=same_spu, at=NOW),
        'SCOPE-OTHER-SPU': history('SCOPE-OTHER-SPU', target=other_sku, at=NOW),
        'SCOPE-UNMAPPED': ingest('SCOPE-UNMAPPED'),
    }
    configs = {
        'sku': {'sku_ids': [sku.id]},
        'spu': {'spu_ids': [sku.spu_id]},
        'sku-and-spu': {'sku_ids': [sku.id, other_sku.id], 'spu_ids': [sku.spu_id]},
    }
    client, _ = inventory_policy_viewer(tenant, configs[mode])

    response = client.get(URL)
    assert response.status_code == 200, response.data
    data = response.data['data']
    assert {item['source_sku'] for item in data['results']} == visible_codes
    assert data['count'] == len(visible_codes)
    assert data['warehouse_options'] == [{'value': warehouse.id, 'label': f'{warehouse.name}（{warehouse.code}）'}]
    export = client.get(EXPORT_URL)
    assert export.status_code == 200
    csv_content = export.content.decode('utf-8-sig')
    for code in rows:
        assert (code in csv_content) == (code in visible_codes)
        assert client.get(f'{URL}{rows[code].id}/mapping/').status_code == (200 if code in visible_codes else 404)

    mapping = client.get(f'{URL}{rows["SCOPE-PRIMARY"].id}/mapping/', {'search': 'SKU'})
    assert mapping.status_code == 200
    expected_candidates = {sku.id}
    if mode == 'spu':
        expected_candidates.add(same_spu.id)
    assert {item['id'] for item in mapping.data['data']['candidates']} == expected_candidates


def test_inventory_policy_dimensions_intersect_warehouse_and_target_sku(inventory_link):
    tenant, warehouse, _, sku, _, history = inventory_link
    other_warehouse = WarehouseMaster.objects.create(
        tenant=tenant, code='scope-other-warehouse', name='Other warehouse', country_code='PH',
        warehouse_type='third_party',
    )
    visible = history('SCOPE-ON-WAREHOUSE', target=sku, at=NOW)
    hidden = history('SCOPE-OTHER-WAREHOUSE', target=sku, at=NOW, wh=other_warehouse)
    client, _ = inventory_policy_viewer(tenant, {
        'warehouse_ids': [warehouse.id], 'sku_ids': [sku.id], 'spu_ids': [sku.spu_id],
    })
    assert [item['id'] for item in client.get(URL).data['data']['results']] == [visible.id]
    assert client.get(f'{URL}{hidden.id}/mapping/').status_code == 404
    assert 'SCOPE-OTHER-WAREHOUSE' not in client.get(EXPORT_URL).content.decode('utf-8-sig')


def test_mapping_target_must_remain_inside_view_and_confirm_sku_spu_policy(inventory_link):
    tenant, _, _, sku, _, history = inventory_link
    allowed_target = ProductSKU.objects.create(tenant=tenant, spu=sku.spu, sku_code='TARGET-ALLOWED')
    same_spu_outside = ProductSKU.objects.create(tenant=tenant, spu=sku.spu, sku_code='TARGET-SKU-OUTSIDE')
    other_spu = ProductSPU.objects.create(tenant=tenant, spu_code='TARGET-OTHER-SPU', product_name='Other')
    other_spu_outside = ProductSKU.objects.create(tenant=tenant, spu=other_spu, sku_code='TARGET-SPU-OUTSIDE')
    row = history('TARGET-MAPPING', target=sku, at=NOW)
    client, _ = inventory_policy_viewer(tenant, {
        'sku_ids': [sku.id, allowed_target.id, other_spu_outside.id], 'spu_ids': [sku.spu_id],
    })
    url = f'{URL}{row.id}/mapping/'
    for target in (same_spu_outside, other_spu_outside):
        result = client.patch(url, {'sku_id': target.id, 'expected_sku_ids': [sku.id], 'confirmed': True}, format='json')
        assert result.status_code == 403, result.data
        row.refresh_from_db()
        assert row.internal_sku_id == sku.id
    result = client.patch(url, {'sku_id': allowed_target.id, 'expected_sku_ids': [sku.id], 'confirmed': True}, format='json')
    assert result.status_code == 200, result.data
    row.refresh_from_db()
    assert row.internal_sku_id == allowed_target.id


def test_mapping_hides_history_outside_inventory_sku_policy(inventory_link):
    tenant, _, _, sku, _, history = inventory_link
    outside = ProductSKU.objects.create(tenant=tenant, spu=sku.spu, sku_code='HISTORY-OUTSIDE')
    history('MIXED-HISTORY', target=outside)
    latest = history('MIXED-HISTORY', target=sku, at=NOW)
    client, _ = inventory_policy_viewer(tenant, {'sku_ids': [sku.id]})
    assert [item['id'] for item in client.get(URL).data['data']['results']] == [latest.id]
    url = f'{URL}{latest.id}/mapping/'
    assert client.get(url).status_code == 404
    assert client.patch(url, {'sku_id': sku.id, 'expected_sku_ids': [sku.id, outside.id], 'confirmed': True}, format='json').status_code == 403


def test_inventory_sku_policy_without_confirm_action_cannot_patch(inventory_link):
    tenant, _, _, sku, _, history = inventory_link
    row = history('READ-ONLY-SKU', target=sku, at=NOW)
    client, _ = inventory_policy_viewer(tenant, {'sku_ids': [sku.id]}, confirm=False)
    assert client.get(f'{URL}{row.id}/mapping/').status_code == 200
    assert client.patch(f'{URL}{row.id}/mapping/', {
        'sku_id': sku.id, 'expected_sku_ids': [sku.id], 'confirmed': True,
    }, format='json').status_code == 403


def test_invalid_inventory_sku_policy_ids_fail_closed_at_read_time(inventory_link):
    from tests.test_sales_management import create_scope

    tenant, _, _, sku, _, history = inventory_link
    history('VALID-SKU', target=sku, at=NOW)
    foreign, _, _, _ = create_scope('foreign-inventory-policy')
    foreign_spu = ProductSPU.objects.create(tenant=foreign, spu_code='FOREIGN-SPU', product_name='Foreign')
    foreign_sku = ProductSKU.objects.create(tenant=foreign, spu=foreign_spu, sku_code='FOREIGN-SKU')
    client, policy = inventory_policy_viewer(tenant, {'sku_ids': [sku.id]})
    for config in ({'sku_ids': [sku.id, foreign_sku.id]}, {'spu_ids': [foreign_spu.id]},
                   {'sku_ids': [True]}, {'spu_ids': ['1']}):
        RoleResourcePolicy.objects.filter(pk=policy.pk).update(config=config)
        assert client.get(URL).status_code == 403
        assert client.get(EXPORT_URL).status_code == 403


@pytest.mark.parametrize('mixed_base_scope', [False, True], ids=['warehouse-only', 'mixed-legacy'])
def test_single_role_warehouse_policy_preserves_platform_mapping_scope(inventory_link, mixed_base_scope):
    tenant, warehouse, _, _, ingest, _ = inventory_link
    allowed_row = ingest('ALLOWED-WAREHOUSE-SKU')
    other_warehouse = WarehouseMaster.objects.create(
        tenant=tenant, code='other-warehouse', name='Other warehouse', country_code='PH',
        warehouse_type='third_party',
    )
    hidden_row = ingest('HIDDEN-WAREHOUSE-SKU', warehouse_id=other_warehouse.id)
    platform = PlatformMaster.objects.get(tenant=tenant)
    store = StoreMaster.objects.get(tenant=tenant)
    other_platform = PlatformMaster.objects.create(
        tenant=tenant, code='tiktok-other', name='TikTok', platform_type='tiktok',
    )
    other_store = StoreMaster.objects.create(
        tenant=tenant, platform=other_platform, code='other-store', name='Other store',
        country_code='PH', currency='PHP',
    )
    allowed_detail = PlatformProductDetail.objects.create(
        tenant=tenant, platform=platform, store=store, platform_variant_id='allowed-detail',
    )
    PlatformProductDetail.objects.create(
        tenant=tenant, platform=other_platform, store=other_store, platform_variant_id='hidden-detail',
    )
    user = user_for(tenant, 'single-role-warehouse-policy')
    role = Role.objects.create(tenant=tenant, name='Single mapping role', code='integration_admin')
    role.permissions.add(
        Permission.objects.get(code='integrations.product_mapping.view'),
        Permission.objects.get(code='listings.product_detail.view'),
    )
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    base_scope = {'warehouse_ids': [warehouse.id]}
    if mixed_base_scope:
        base_scope['platform_ids'] = [platform.id]
    DataScope.objects.create(
        tenant=tenant, role=role, scope_type=DataScope.ScopeType.CUSTOM,
        config=base_scope,
    )
    RoleResourcePolicy.objects.create(
        tenant=tenant, role=role, resource_code='platform_product_details',
        scope_type=DataScope.ScopeType.CUSTOM, config={'platform_ids': [platform.id]},
    )
    RoleResourcePolicy.objects.create(
        tenant=tenant, role=role, resource_code='integrations.product_mapping',
        scope_type=DataScope.ScopeType.CUSTOM, config={'platform_ids': [platform.id]},
    )

    def make_mapping(label, mapping_platform, mapping_store):
        platform_code = mapping_platform.platform_type
        config = PlatformIntegrationConfig.objects.create(
            tenant=tenant, platform=platform_code, account_alias=f'mapping-{label}',
            status=PlatformIntegrationConfig.Status.VERIFIED, regions=['PH'], created_by=user,
        )
        external_id = f'mapping-{label}'
        identity = marketplace_identity_key(platform_code, 'PH', external_id)
        with authorization_service_write():
            authorization = MarketplaceStoreAuthorization.objects.create(
                tenant=tenant, integration_config=config, store=mapping_store,
                platform=platform_code, region='PH', platform_store_id=external_id,
                platform_identity_key=identity, active_platform_identity_key=identity,
                active_store_binding_key=marketplace_store_binding_key(tenant.id, platform_code, mapping_store.id),
                merchant_subject_id=f'merchant-{label}', credential_id=f'credential-{label}',
                token_id=f'token-{label}', credential_mask={'token': '********'},
                shop_cipher=f'cipher-{label}' if platform_code == 'tiktok' else '',
                status=MarketplaceStoreAuthorization.Status.ACTIVE, created_by=user, updated_by=user,
            )
        with store_mapping_service_write():
            store_mapping = MarketplaceStoreMapping.objects.create(
                tenant=tenant, platform=platform_code, store=mapping_store,
                authorization=authorization, platform_store_id=external_id,
                platform_identity_key=identity, platform_subject_id=f'subject-{label}',
                region='PH', timezone='Asia/Manila', currency='PHP',
                status=MarketplaceStoreMapping.Status.ACTIVE,
                mapping_source=MarketplaceStoreMapping.MappingSource.SYNTHETIC_FIXTURE,
                mapped_by=user,
            )
        with product_mapping_service_write():
            return MarketplaceProductMapping.objects.create(
                tenant=tenant, platform=platform_code, store_mapping=store_mapping,
                platform_product_id=f'product-{label}', platform_variant_id=f'variant-{label}',
                platform_sku=f'sku-{label}', status=MarketplaceProductMapping.Status.UNMAPPED,
                mapping_source=MarketplaceProductMapping.MappingSource.MANUAL,
                created_by=user, updated_by=user,
            )

    allowed_mapping = make_mapping('allowed', platform, store)
    hidden_mapping = make_mapping('hidden', other_platform, other_store)
    client = client_for(user)
    mapping_url = '/api/internal/integrations/product-mappings/'
    detail_url = '/api/internal/listings/product-details/'

    # The legacy mixed scope fails closed without an inventory-specific policy.
    assert UserRole.objects.filter(user=user).count() == 1
    if mixed_base_scope:
        assert client.get(URL).status_code == 403
        assert client.get(EXPORT_URL).status_code == 403
    initial_mappings = client.get(mapping_url)
    assert initial_mappings.status_code == 200, initial_mappings.data
    assert {item['id'] for item in initial_mappings.data['data']['results']} == {allowed_mapping.id, hidden_mapping.id}
    initial_details = client.get(detail_url)
    assert initial_details.status_code == 200, initial_details.data
    assert [item['id'] for item in initial_details.data['data']['results']] == [allowed_detail.id]

    RoleResourcePolicy.objects.create(
        tenant=tenant, role=role, resource_code='commerce.inventory',
        scope_type=DataScope.ScopeType.CUSTOM, config={'warehouse_ids': [warehouse.id]},
    )
    response = client.get(URL)
    assert response.status_code == 200, response.data
    assert [item['id'] for item in response.data['data']['results']] == [allowed_row.id]
    assert [item['value'] for item in response.data['data']['warehouse_options']] == [warehouse.id]
    assert client.get(f'{URL}{allowed_row.id}/mapping/').status_code == 200
    assert client.get(f'{URL}{hidden_row.id}/mapping/').status_code == 404
    export = client.get(EXPORT_URL)
    assert export.status_code == 200
    assert 'ALLOWED-WAREHOUSE-SKU' in export.content.decode('utf-8-sig')
    assert 'HIDDEN-WAREHOUSE-SKU' not in export.content.decode('utf-8-sig')

    platform_mappings = client.get(mapping_url)
    assert platform_mappings.status_code == 200, platform_mappings.data
    assert {item['id'] for item in platform_mappings.data['data']['results']} == {allowed_mapping.id, hidden_mapping.id}
    platform_details = client.get(detail_url)
    assert platform_details.status_code == 200, platform_details.data
    assert [item['id'] for item in platform_details.data['data']['results']] == [allowed_detail.id]


def test_audit_failure_rolls_back_manual_link(inventory_link):
    tenant, _, _, sku, ingest, _ = inventory_link
    row = ingest('UNKNOWN')
    client = viewer(tenant)
    with patch('apps.listings.warehouse_sku_views.IntegrationAuditLog.objects.create', side_effect=RuntimeError('audit unavailable')):
        with pytest.raises(RuntimeError):
            client.patch(f'{URL}{row.id}/mapping/', {'sku_id': sku.id, 'expected_sku_ids': [], 'confirmed': True}, format='json')
    row.refresh_from_db()
    assert row.internal_sku_id is None



def test_api_admin_identity_does_not_grant_inventory_business_scope(inventory_link):
    tenant = inventory_link[0]
    user = user_for(tenant, 'admin-without-inventory-scope')
    api_administrator(user)
    assert client_for(user).get(URL).status_code == 403


def test_legacy_inventory_grant_does_not_grant_api_management(inventory_link):
    tenant = inventory_link[0]
    user = user_for(tenant, 'ordinary-inventory-mapping')
    grant(user, 'integrations.product_mapping.view')
    assert client_for(user).get(URL).status_code == 403


def test_hualei_unreported_on_hand_is_unknown_in_mapping_ui(inventory_link):
    from apps.listings.warehouse_sku_views import WarehouseRowSerializer
    tenant, warehouse, run, sku, ingest, history = inventory_link
    run.sync_job.integration_config.platform = "hualei_wms"
    run.sync_job.integration_config.save(update_fields=["platform"])
    row = ingest("HU-WAREHOUSE-CODE", seller_sku="HU-CUSTOM-CODE", provided_quantity_fields=["available_qty"])
    assert WarehouseRowSerializer(row).data["on_hand_qty"] is None
    assert row.on_hand_qty == 10
