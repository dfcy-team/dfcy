"""Regression coverage for raw, unmapped inventory through shared API routes."""
from tests.test_country_inventory_decisions import facts, stock
from tests.test_supply_chain_v2_logistics import client

URL = '/api/internal/commerce/inventory/category-query/'


def test_unmapped_category_alias_preserves_unknown_quantities_without_batch_fields(facts):
    f = facts
    orphan = stock(f['tenant'], f['warehouse'], f['sku'], source='RAW-UNKNOWN',
                   suffix='cloud583-raw-unknown')
    orphan.internal_sku = None
    orphan.on_hand_qty = 12
    orphan.available_qty = 7
    orphan.provided_quantity_fields = ['on_hand_qty']
    orphan.save()
    api = client(f['actor'])
    base = {'country_id': f['country'].pk}

    for params in ({**base, 'level': 'unmapped'}, {**base, 'category_id': -1}):
        response = api.get(URL, params)
        assert response.status_code == 200, response.data
        data = response.data['data']
        row = next(item for item in data['results'] if item['source_sku'] == 'RAW-UNKNOWN')
        assert row['on_hand_qty'] == 12
        assert row['available_qty'] is None
        assert not any('run' in key or 'provided' in key for key in row)
        assert data['summary']['available'] is None


def test_unmapped_unknown_negative_and_failed_batch_quantities_are_not_reported(facts):
    f = facts
    orphan = stock(f['tenant'], f['warehouse'], f['sku'], source='RAW-FAILED',
                   suffix='cloud583-raw-failed')
    orphan.internal_sku = None
    orphan.on_hand_qty = 20
    orphan.available_qty = 9
    orphan.provided_quantity_fields = ['on_hand_qty', 'available_qty']
    orphan.source_run.failed_count = 1
    orphan.source_run.save(update_fields=['failed_count'])
    orphan.save()

    response = client(f['actor']).get(URL, {'country_id': f['country'].pk, 'level': 'unmapped'})
    assert response.status_code == 200, response.data
    row = next(item for item in response.data['data']['results'] if item['source_sku'] == 'RAW-FAILED')
    assert row['on_hand_qty'] is None
    assert row['available_qty'] is None
    assert response.data['data']['summary']['available'] is None
