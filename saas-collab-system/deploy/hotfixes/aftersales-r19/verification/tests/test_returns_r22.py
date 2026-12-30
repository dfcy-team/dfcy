from unittest.mock import patch

import pytest
from apps.sales_management.return_lookup import query_return
from apps.sales_management.aftersales_models import WarehouseReturnReceipt
from tests.test_order_aftersales import case_data
from tests.test_aftersales_return_lookup import authorize

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('tracking,warehouse,state', [
    ('ab123', 'PH', 'unverified'),
    ('AB123', 'OTHER', 'unverified'),
    ('XX123', 'PH', 'incomplete'),
])
def test_tracking_discrepancy_never_receives(case_data, tracking, warehouse, state):
    user, wh, order, case = case_data
    authorize(user, wh)
    case.warehouse = wh
    case.tracking_no = 'AB123'
    case.save()
    data = dict(code=0, data=dict(warehouseCode=warehouse, returnId='R1',
        trackingNo=tracking, status=1, skuList=[dict(sku='SKU', receiveCount=1)]))
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient.__init__', return_value=None), \
         patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient.authorization', create=True) as binding, \
         patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient._signed_post', return_value=data):
        binding.external_warehouse_code = 'PH'
        report = query_return(user, case)
    case.refresh_from_db()
    assert report['status'] == case.lookup_state == state
    assert case.return_status == 'review'
    assert not WarehouseReturnReceipt.objects.exists()
    assert not case.allocations.exists()
