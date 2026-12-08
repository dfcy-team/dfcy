from apps.sales_management.inventory_dashboard_business_counts import classify_decisions, covered_counts
import pytest
from datetime import timedelta
from django.utils import timezone
from apps.permissions.models import Permission, DataScope
from apps.alerts.models import InventoryWarningRun, InventoryWarningRow
from apps.supply_chain.models import ReplenishmentStrategy, ReplenishmentCalculationJob, ReplenishmentCalculationRow, domain_write
from tests.test_supply_chain_v2_foundation import world
from tests.test_supply_dashboard_inventory import inventory_facts
from tests.test_sales_management import user_for, grant


@pytest.fixture
def scoped_formal_cards(inventory_facts):
    f = inventory_facts
    actor = user_for(f['tenant'], 'formal-cards-menu-only')
    code = 'menu.sales_management.inventory_workbench.view'
    grant(actor, code, DataScope.ScopeType.CUSTOM, {'regions': ['US'], 'sku_ids': [f['sku'].pk]})
    menu = Permission.objects.get(code=code)
    menu.permission_type = 'menu'
    menu.metadata = {'action_codes': ['sales_management.view'], 'status': 'active'}
    menu.save()
    now = timezone.now()
    for country, sku, flag in [(f['world']['country'], f['sku'], 'forecast_stockout'),
                               (f['world']['country'], f['world']['sku_b'], 'excess_stock'),
                               (f['world']['country_ca'], f['sku'], 'excess_stock')]:
        run, _ = InventoryWarningRun.objects.get_or_create(tenant=f['tenant'], country=country,
            defaults={'status': 'ready', 'completed_at': now, 'config': {'private': 'must-not-leak'}})
        InventoryWarningRow.objects.create(run=run, sku=sku, spu=sku.spu, **{flag: True},
            payload={'private': 'must-not-leak', 'warning': {'maximum_shortage_quantity': '7', 'first_shortage_date': '2026-12-10'}})
    with domain_write():
        strategy = ReplenishmentStrategy.objects.create(tenant=f['tenant'], country=f['world']['country'],
            name='Formal cards', created_by=f['actor'], sales_weights={'7': 50, '15': 30, '30': 20})
    from apps.sales_management.inventory_dashboard_formal_cards import _full_country_key
    job = ReplenishmentCalculationJob.objects.create(tenant=f['tenant'], requested_by=f['actor'],
        country=f['world']['country'], strategy=strategy, strategy_version=strategy.version,
        business_date=now.date(), config={'daily': {'key': _full_country_key(f['tenant'].pk, strategy.country_id, strategy.pk, strategy.version), 'day': now.date().isoformat()},
            'private': 'must-not-leak'}, candidate_ids=[f['sku'].pk, f['world']['sku_b'].pk],
        permission_signature='a'*64, status='completed', total=2, processed=2,
        expires_at=now+timedelta(hours=3), hard_deadline=now+timedelta(hours=1))
    for sku, category in [(f['sku'], 'purchase'), (f['world']['sku_b'], 'sufficient')]:
        ReplenishmentCalculationRow.objects.create(job=job, sku_id=sku.pk, sku_code=sku.sku_code,
            risk_level='low', payload={'private': 'must-not-leak',
                'business_decision': {'category': category, 'requires_expedite': False}})
    return f, actor, job


@pytest.mark.django_db
def test_menu_only_formal_rows_intersect_country_sku_without_source_action_grants(scoped_formal_cards):
    import json
    from apps.sales_management.inventory_dashboard_formal_cards import country_cards
    from apps.permissions.services import check_user_permission
    f, actor, job = scoped_formal_cards
    assert not check_user_permission(actor, 'alerts.view')
    assert not check_user_permission(actor, 'supply.v2.view')
    alerts, daily = country_cards(actor, {'site_code': 'US'})
    assert [x['country_code'] for x in alerts] == ['US']
    assert alerts[0]['summary']['forecast_stockout'] == 1
    assert alerts[0]['summary']['excess_stock'] == 0
    assert alerts[0]['results'][0]['maximum_shortage_quantity'] == '7'
    assert daily[0]['job_id'] == str(job.pk)
    assert daily[0]['business_counts_meta']['known_counts'] == {
        'purchase': 1, 'expedite': 0, 'no_sales': 0, 'sufficient': 0}
    assert daily[0]['country_metrics_allocated'] is False
    assert 'must-not-leak' not in json.dumps([alerts, daily])
    from django.core.cache.backends.locmem import LocMemCache
    from apps.commerce.inventory_batch_reading import publish_complete_run
    from apps.sales_management.inventory_dashboard_access import resolve_inventory_access
    from apps.sales_management.inventory_dashboard_precompute import build_core, read_core
    snapshot = f['current']
    source_run = snapshot.source_run
    source_run.status = 'success'
    source_run.finished_at = timezone.now()
    source_run.save(update_fields=['status', 'finished_at'])
    publish_complete_run(tenant_id=actor.tenant_id, warehouse_id=snapshot.warehouse_id,
        run_id=source_run.pk, expected_count=1)
    current, fingerprint = resolve_inventory_access(actor)
    cache = LocMemCache('formal-card-core-flow', {})
    from apps.commerce.inventory_warehouse_sources import SOURCE_SCOPE
    spec = dict(cache=cache, tenant_id=actor.tenant_id, actor_id=current.pk,
        scope_fingerprint=fingerprint, platform=SOURCE_SCOPE,
        warehouse_ids=[snapshot.warehouse_id], site_code='US')
    built = build_core(**spec)
    data = read_core(**spec, result_id=built['result_key'])
    assert data['alerts']['items'][0]['summary']['forecast_stockout'] == 1
    assert data['replenishment']['items'][0]['business_counts_meta']['known_counts']['purchase'] == 1
    assert 'must-not-leak' not in json.dumps(data, default=str)

    # A country-count source failure leaves the already-built core and alerts intact.
    from unittest.mock import patch
    failure_spec = {**spec, 'cache': LocMemCache('formal-card-core-flow-failure', {})}
    with patch('apps.sales_management.inventory_dashboard_formal_cards.classify_decisions',
               side_effect=RuntimeError('private source detail')):
        failed_counts = build_core(**failure_spec)
    assert failed_counts['status'] == 'ready'
    degraded = read_core(**failure_spec, result_id=failed_counts['result_key'])
    assert degraded['alerts']['items'][0]['summary']['forecast_stockout'] == 1
    item = degraded['replenishment']['items'][0]
    assert item['business_counts'] is None
    assert item['business_counts_meta']['status'] == 'unavailable'
    assert item['business_counts_meta']['known_counts'] is None
    assert 'private source detail' not in json.dumps(degraded, default=str)


@pytest.mark.django_db
def test_country_count_permission_errors_fail_closed(scoped_formal_cards):
    from unittest.mock import patch
    from rest_framework.exceptions import PermissionDenied
    from apps.sales_management.inventory_dashboard_formal_cards import country_cards
    _, actor, _ = scoped_formal_cards
    with patch('apps.sales_management.inventory_dashboard_formal_cards._latest_daily',
               side_effect=PermissionDenied('scope revoked')):
        with pytest.raises(PermissionDenied):
            country_cards(actor, {'site_code': 'US'})
    from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
    with patch('apps.sales_management.inventory_dashboard_formal_cards._latest_daily',
               side_effect=DjangoPermissionDenied('scope revoked')):
        with pytest.raises(DjangoPermissionDenied):
            country_cards(actor, {'site_code': 'US'})


@pytest.mark.django_db
@pytest.mark.parametrize('invalid', ['expired', 'unprocessed', 'missing_row', 'platform', 'strategy_version', 'daily_day', 'private_key'])
def test_invalid_daily_snapshot_is_not_exposed(scoped_formal_cards, invalid):
    from apps.sales_management.inventory_dashboard_formal_cards import country_cards
    _, actor, job = scoped_formal_cards
    if invalid == 'expired': job.expires_at = timezone.now()-timedelta(seconds=1)
    elif invalid == 'unprocessed': job.processed = 1
    elif invalid == 'missing_row': job.rows.filter(sku_id=job.candidate_ids[-1]).delete()
    elif invalid == 'platform': job.config['parameters'] = {'analysis_mode': 'platform'}
    elif invalid == 'strategy_version': job.strategy_version += 1
    elif invalid == 'daily_day': job.config['daily'].pop('day')
    elif invalid == 'private_key': job.config['daily']['key'] = 'private-one-sku'
    job.save()
    _, daily = country_cards(actor, {'site_code': 'US'})
    assert daily[0]['job_id'] is None
    assert daily[0]['business_counts_meta']['known_counts'] is None


@pytest.mark.django_db
def test_category_virtual_and_warehouse_filters_do_not_escape_projection(scoped_formal_cards):
    from apps.sales_management.inventory_dashboard_formal_cards import country_cards
    _, actor, _ = scoped_formal_cards
    assert country_cards(actor, {'category_id': 999999}) == ([], [])
    assert country_cards(actor, {'warehouse_ids': [999999]}) == ([], [])


@pytest.mark.django_db
def test_full_inventory_scope_keeps_complete_country_business_counts(scoped_formal_cards):
    from apps.permissions.models import UserRole
    from apps.sales_management.inventory_dashboard_formal_cards import country_cards
    f, actor, job = scoped_formal_cards
    canonical_id = job.pk
    # A newer private one-SKU job must not eclipse the canonical full-country source.
    import uuid
    job.pk = uuid.uuid4()
    job.config = {'daily': {'key': 'newer-private-one-sku', 'day': timezone.now().date().isoformat()}}
    job.total = job.processed = 1
    job.save()
    ReplenishmentCalculationRow.objects.create(job=job, sku_id=f['sku'].pk, sku_code=f['sku'].sku_code,
        risk_level='low', payload={'business_decision': {'category': 'sufficient', 'requires_expedite': False}})
    scope = DataScope.objects.get(role_id=UserRole.objects.get(user=actor).role_id)
    scope.scope_type = 'all'
    scope.config = {}
    scope.save(update_fields=['scope_type', 'config'])
    alerts, daily = country_cards(actor, {'site_code': 'US', 'warehouse_id': f['current'].warehouse_id})
    assert alerts[0]['scope'] == 'country'
    assert alerts[0]['summary']['excess_stock'] == 1
    assert daily[0]['business_counts_meta']['status'] == 'ready'
    assert daily[0]['job_id'] == str(canonical_id)
    assert daily[0]['business_counts'] == {'purchase': 1, 'expedite': 0, 'no_sales': 0, 'sufficient': 1}
    assert daily[0]['country_metrics_allocated'] is False


@pytest.mark.django_db
def test_full_country_key_matches_source_daily_key_identity():
    from types import SimpleNamespace
    from apps.supply_chain.daily_replenishment import daily_key
    from apps.sales_management.inventory_dashboard_formal_cards import _full_country_key
    assert _full_country_key(1, 2, 3, 4) == daily_key(SimpleNamespace(tenant_id=1, pk=9), 2, 3, 4,
        _scope_state=([], True))


def test_formal_card_counts_keep_unknown_rows_partial():
    counts, rows, missing = classify_decisions([
        {"category": "purchase", "requires_expedite": False},
        {"category": "sufficient", "requires_expedite": False},
        None,
    ])
    complete, known = covered_counts(counts, rows, missing, 3)
    assert rows == 3 and missing == 1
    assert complete is None
    assert known["purchase"] == 1 and known["sufficient"] == 1


def test_formal_reader_does_not_import_source_api_gates():
    import inspect
    from apps.sales_management import inventory_dashboard_formal_cards as reader
    source = inspect.getsource(reader)
    assert "warning_list" not in source
    assert "DailyLatest" not in source
    assert "business_counts_for" not in source
