from unittest.mock import patch
import pytest
from rest_framework.exceptions import ValidationError
from apps.sales_management import return_lookup as lookup
from apps.sales_management.aftersales_models import WarehouseReturnLine
from tests.test_order_aftersales import case_data, receipt
from tests.test_aftersales_return_lookup import authorize


@pytest.mark.django_db
@pytest.mark.parametrize('status,good,valid', [('4', 0, True), ('1', 0, False), ('4', 1, False), ('4', False, False)])
def test_partial_grading(case_data, status, good, valid):
    user, warehouse, order, case = case_data
    auth = authorize(user, warehouse)
    case.warehouse = warehouse
    case.tracking_no = 'RT'
    case.save()
    data = receipt(order, warehouse, 2)
    data.update(provider_status=status, received_at=None, tracking_no='RT')
    data['lines'][0]['quality'] = dict(good=good, bad=0, destroyed=0)
    with patch('apps.permissions.ui_p6_scopes.integration_values_allowed', return_value=True), patch.object(
            lookup, 'JifengWmsReadonlyClient') as client:
        client.return_value.fetch_return_detail.return_value = data
        if valid:
            assert lookup.query_return(user, case, authorization_id=auth.pk)['status'] == 'matched'
            row = WarehouseReturnLine.objects.get(receipt__warehouse=warehouse)
            assert row.received_quantity == 2 and row.quality == {} and not row.receipt.received_at
        else:
            with pytest.raises(ValidationError):
                lookup.query_return(user, case, authorization_id=auth.pk)
            assert not WarehouseReturnLine.objects.filter(receipt__warehouse=warehouse).exists()


@pytest.mark.parametrize('category,expected', [('timeout_uncertain', 2), ('tls_failure', 1), ('', 1)])
def test_read_retry(category, expected):
    cause = RuntimeError()
    cause.category = category
    error = ValidationError('unconfirmed')
    error.__context__ = cause
    with patch('apps.integrations.warehouse_api_service.execute_operation', side_effect=error) as call:
        with pytest.raises(ValidationError):
            lookup._read_asn(actor=None, authorization=None, name='GLINK_QUERY_ASN_NOTIFY', payload={})
        assert call.call_count == expected


def test_batch_timeout_rechecks_once_but_never_replays_writes():
    transport = RuntimeError()
    transport.category = 'timeout_uncertain'
    masked = ValidationError('masked')
    masked.__context__ = transport
    error = ValidationError('unconfirmed')
    error.__context__ = masked
    with patch('apps.integrations.warehouse_api_service.execute_operation',
               side_effect=[error, {'data': {}}]) as call:
        assert lookup._read_asn(actor=None, authorization=None, name='GLINK_BATCH_QUERY_ASN_NOTIFY',
                                payload={}) == {'data': {}}
        with pytest.raises(ValidationError):
            lookup._read_asn(actor=None, authorization=None, name='WRITE', payload={})
        assert call.call_count == 2
