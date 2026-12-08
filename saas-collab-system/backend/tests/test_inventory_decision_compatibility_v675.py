"""Legacy observation rules and explicit published multi-source boundaries."""
import pytest
from apps.commerce import country_decisions as domain
from apps.commerce.inventory_batch_reading import publish_complete_run
from apps.commerce.operations_public_inventory import operations_inventory_context
from apps.products.models import ProductSPU
from tests.test_country_inventory_decisions import clock, facts
from tests.test_best_country_inventory_scope import scoped_actor, snapshot, warehouse
from tests.test_sales_management import create_run

pytestmark = pytest.mark.django_db


def publish(f, row):
    return publish_complete_run(tenant_id=f['tenant'].pk, warehouse_id=row.warehouse_id,
                                run_id=row.source_run_id, expected_count=1)


def test_inactive_provider_evidence_is_public_only(facts):
    f = facts
    wh = warehouse(f, 'inactive-best')
    wh.status = 'inactive'; wh.save(update_fields=['status'])
    row = snapshot(f, wh, f['sku'], 'inactive-best-stock', bind=True, quantity=7)
    actor = scoped_actor(f, 'inactive-best-reader', {'platforms': [domain.BEST]})
    assert not domain.countries_for(actor, include_best=True).exists()
    assert not domain.skus_for(actor, f['country'], include_best=True).exists()
    batch = publish(f, row)
    providers = domain._inventory_source_providers(actor)
    assert list(domain.countries_for(actor, include_best=True, source_providers=providers)) == [f['country']]
    context, meta = operations_inventory_context(actor, f['country'], {}, {})
    assert context['by_sku'][f['sku'].pk][0].available_qty == 7
    assert batch.pk in meta['selected_batch_ids']


@pytest.mark.parametrize('bound', [False, True])
def test_unpublished_source_does_not_erase_a_published_warehouse(facts, bound):
    f = facts
    row = snapshot(f, f['warehouse'], f['sku'], 'published-third-party', provider='hualei_wms', bind=True, quantity=17)
    batch = publish(f, row)
    pending = warehouse(f, 'pending-third-party')
    if bound:
        pending_row = snapshot(f, pending, f['sku'], 'pending-third-party-row', provider='hualei_wms', bind=True, quantity=999)
        job = pending_row.source_run.sync_job
    else:
        job = create_run(f['tenant'], 'inventory_snapshot', 'unbound-disabled', platform='hualei_wms').sync_job
    job.is_enabled = False; job.save(update_fields=['is_enabled'])
    context, meta = operations_inventory_context(f['actor'], f['country'], {}, {})
    assert [(r.warehouse_id, r.available_qty) for r in context['by_sku'][f['sku'].pk]] == [(f['warehouse'].pk, 17)]
    assert meta['selected_batch_ids'] == [batch.pk]
    again, pinned = operations_inventory_context(f['actor'], f['country'], {}, {}, meta['inventory_token'])
    assert [r.available_qty for r in again['by_sku'][f['sku'].pk]] == [17]
    assert pinned['selected_batch_ids'] == [batch.pk]
    if bound: assert pending.pk in meta['missing_warehouse_ids']


def test_legacy_token_rechecks_current_product_scope_before_counts(facts):
    f = facts
    actor = scoped_actor(f, 'scoped-spu-token', {'warehouse_ids': [f['warehouse'].pk], 'spu_ids': [f['spu'].pk]})
    first, meta = operations_inventory_context(actor, f['country'], {}, {})
    assert f['sku'].pk in first['by_sku']
    moved = ProductSPU.objects.create(tenant=f['tenant'], spu_code='moved-spu', product_name='Moved')
    f['sku'].spu = moved; f['sku'].save(update_fields=['spu'])
    replay, _ = operations_inventory_context(actor, f['country'], {}, {}, meta['inventory_token'])
    assert f['sku'].pk not in replay['by_sku']
