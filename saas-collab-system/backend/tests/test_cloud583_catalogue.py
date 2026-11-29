from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from rest_framework.exceptions import ValidationError
from apps.integrations.best_glink import BestGlinkClient


def client(rows):
    return SimpleNamespace(config=SimpleNamespace(platform_config={'customer_code': 'C'}),
                           query=Mock(return_value={'itemList': rows, 'total': len(rows)}))


def test_catalogue_returns_only_verified_complete_known_skus():
    c = client([{'sku': 'A', 'customerCode': 'C'}])
    rows, cursor = BestGlinkClient.fetch_catalogue_page(c, 0, ['A'])
    assert rows == [{'sku': 'A', 'customerCode': 'C'}] and cursor is None
    c.query.assert_called_once_with('GLINK_QUERY_ITEM_NOTIFY', {'skus': ['A'], 'page': 1, 'pageSize': 100})


def test_catalogue_capability_and_frozen_scope_survive_current_job_changes():
    from apps.integrations.adapters import BestWarehouseCatalogueAdapter
    from apps.integrations.platform_capabilities import supports_resource
    assert supports_resource('best_ecapi', 'warehouse_catalogue', 'live_readonly')
    assert not supports_resource('best_ecapi', 'warehouse_catalogue', 'live_write')
    adapter = object.__new__(BestWarehouseCatalogueAdapter)
    adapter.scope = {'sku_codes': ['FROZEN']}
    provider = SimpleNamespace(fetch_catalogue_page=Mock(return_value=([], None)))
    adapter._client = lambda: provider
    job = SimpleNamespace(sync_scope={'query': {'sku_codes': ['CHANGED']}})
    assert adapter.fetch_page(job, '1') == {'records': [], 'next_cursor': ''}
    provider.fetch_catalogue_page.assert_called_once_with(1, ['FROZEN'])


@pytest.mark.parametrize('rows', [[], [{'sku': 'A', 'customerCode': 'OTHER'}],
    [{'sku': 'B', 'customerCode': 'C'}], [{'sku': 'A', 'customerCode': 'C'}]*2])
def test_catalogue_rejects_missing_foreign_or_duplicate_rows(rows):
    with pytest.raises(ValidationError):
        BestGlinkClient.fetch_catalogue_page(client(rows), 0, ['A'])


@pytest.mark.parametrize('offset', [-1, 1, True, 100])
def test_catalogue_invalid_offset_fails_before_query(offset):
    c = client([])
    with pytest.raises(ValidationError):
        BestGlinkClient.fetch_catalogue_page(c, offset, ['A'])
    c.query.assert_not_called()
