import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from tests.test_order_aftersales import case_data
from tests.test_aftersales_actions import BASE, client_for, example

pytestmark = pytest.mark.django_db


def test_count_skips_display_union_and_preserves_paging(case_data):
    user, _, order, _ = case_data
    api = client_for(user)
    with CaptureQueriesContext(connection) as logs:
        first = api.get(BASE, {'page_size': 1}).json()['data']
    logs = list(logs)
    assert first['count'] == 1
    assert first['results'][0]['source_key'] == f'cancelled:{order.pk}'
    for sort in ('new', 'old', 'due'):
        other = api.get(BASE, {'page': 2, 'page_size': 1, 'sort': sort}).json()['data']
        assert other == {'count': 1, 'results': []}
    assert api.get(BASE, {'source_type': 'refund_return'}).json()['data']['count'] == 0
    assert not any(q['sql'].upper().startswith('SELECT COUNT(') and 'UNION ALL' in q['sql'] for q in logs)


@pytest.mark.parametrize('sort', ['new', 'old', 'due'])
def test_mixed_pages_and_sku_count(example, sort):
    user, order, refund, _ = example
    order.normalized_status = 'cancelled'
    order.save(update_fields=['normalized_status'])
    api = client_for(user)
    pages = [api.get(BASE, {'page': page, 'page_size': 1, 'sort': sort}).json()['data']
             for page in (1, 2)]
    assert [p['count'] for p in pages] == [2, 2]
    assert {p['results'][0]['source_key'] for p in pages} == {
        f'cancelled:{order.pk}', f'refund:{refund.pk}'}
    line = order.items.first()
    line.pk = None
    line.external_line_id = 'second-r23'
    line.save()
    match = api.get(BASE, {'sku': line.seller_sku, 'sort': sort}).json()['data']
    assert match['count'] == len(match['results']) == 1
    assert match['results'][0]['source_key'] == f'cancelled:{order.pk}'
