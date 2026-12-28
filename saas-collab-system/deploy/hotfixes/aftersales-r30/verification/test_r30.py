import pytest
pytestmark = pytest.mark.django_db
from tests.test_order_aftersales import case_data, receipt, ingest_receipt
from tests.test_aftersales_actions import BASE, example, client_for
from apps.sales_management.aftersales_api import list_record


def test_quality_pending_without_exposing_credit(case_data):
    user, warehouse, order, case = case_data
    case.expectation_reviewed = True
    case.expected_skus = {'SKU-aftersales': 3}
    case.save()
    value = receipt(order, warehouse, 3)
    value['lines'][0]['quality'] = {'good': 1, 'bad': 1, 'destroyed': 1}
    ingest_receipt(user, warehouse, value, source='api')
    order.route = 'returned'
    order.display_items = []
    assert list_record(order, case)['receipts'][0]['pending_bad'] == 1
    case.allocations.update(recovered_cny=0)
    assert list_record(order, case)['receipts'][0]['pending_bad'] == 0


def test_landing(example):
    user, order, refund, _ = example
    order.normalized_status = 'cancelled'
    order.save()
    api = client_for(user)
    params = dict(unified=1, hide_exempt=1, sort='platform', phase_group='pending', source_type='refund_return')
    data = api.get(BASE, params).json()['data']
    assert data['count'] == 1 and data['results'][0]['source_key'] == f'refund:{refund.pk}'
    assert api.get(BASE, dict(unified=1, source_type='cancelled')).json()['data']['count'] == 1
