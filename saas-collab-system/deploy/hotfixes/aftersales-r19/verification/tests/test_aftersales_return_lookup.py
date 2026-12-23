from unittest.mock import Mock, patch

import pytest
from rest_framework.exceptions import ValidationError

from apps.integrations.models import PlatformIntegrationConfig, WarehouseAuthorization, authorization_service_write
from apps.masterdata.models import WarehouseMaster
from apps.sales_management.return_lookup import query_return
from apps.sales_management.aftersales_models import WarehouseReturnReceipt
from tests.test_order_aftersales import case_data, receipt
from tests.test_sales_management import client_for

pytestmark = pytest.mark.django_db


def authorize(user, warehouse):
    with authorization_service_write():
        config = PlatformIntegrationConfig.objects.create(tenant=user.tenant, platform='jifeng_wms',
            account_alias=warehouse.code, credential_id='synthetic-reference', created_by=user)
        return WarehouseAuthorization.objects.create(tenant=user.tenant, warehouse=warehouse,
            integration_config=config, provider='jifeng_wms', credential_id='synthetic-reference',
            status='active', created_by=user, updated_by=user)


@pytest.mark.parametrize('second_result', ['not_found', 'failure', 'match'])
def test_outbound_warehouse_limits_lookup_even_when_other_warehouse_matches(case_data, second_result):
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, warehouse, order, case = case_data
    OrderWarehouseLookup.objects.create(order=order, warehouse=warehouse, status='matched',
        snapshot={'packages': [{'shipped_at_utc': '2026-09-01T00:00:00Z'}]})
    authorize(user, warehouse)
    other = WarehouseMaster.objects.create(tenant=user.tenant, code='SECOND', name='Second',
        country_code=warehouse.country_code, warehouse_type='third_party')
    authorize(user, other)
    case.tracking_no = 'REVERSE'
    case.save()
    value = receipt(order, warehouse, quantity=2)
    value.update(tracking_no='REVERSE', received_at=None)

    def client(config, auth):
        if auth.warehouse_id == warehouse.pk or second_result == 'match':
            return Mock(fetch_return_detail=Mock(return_value=value))
        error = ValidationError('not found', code='return_not_found') if second_result == 'not_found' else RuntimeError('private')
        return Mock(fetch_return_detail=Mock(side_effect=error))

    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient', side_effect=client) as factory:
        report = query_return(user, case)
    assert factory.call_count == 1
    case.refresh_from_db()
    assert report['status'] == 'matched'
    assert case.warehouse_id == warehouse.pk
    assert case.return_status == 'arrived'
    assert WarehouseReturnReceipt.objects.get().received_at is None
    assert 'private' not in str(report)


@pytest.mark.parametrize('status,packages', [('ambiguous', [{'shipped_at_utc': '2026-09-01T00:00:00Z'}]),
    ('matched', []), ('not_found', [])])
def test_unconfirmed_outbound_warehouse_never_queries_all_country_warehouses(case_data, status, packages):
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, warehouse, order, case = case_data
    authorize(user, warehouse)
    OrderWarehouseLookup.objects.create(order=order, warehouse=warehouse, status=status,
        snapshot={'packages': packages})
    case.tracking_no = 'REVERSE'
    case.save()
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient') as factory:
        with pytest.raises(ValidationError, match='实际出库仓库'):
            query_return(user, case)
    factory.assert_not_called()
    assert not WarehouseReturnReceipt.objects.exists()


def test_bound_case_does_not_query_other_warehouse_and_no_result_is_not_failure(case_data):
    user, warehouse, _, case = case_data
    authorize(user, warehouse)
    other = WarehouseMaster.objects.create(tenant=user.tenant, code='OTHER', name='Other',
        country_code='TH', warehouse_type='third_party')
    authorize(user, other)
    case.warehouse, case.tracking_no = warehouse, 'REVERSE'
    case.save()
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient') as factory:
        factory.return_value.fetch_return_detail.side_effect = ValidationError('empty', code='return_not_found')
        report = query_return(user, case)
    assert factory.call_count == 1 and report['status'] == 'not_found'
    case.refresh_from_db()
    assert case.return_status == 'pending'


def test_single_case_endpoint_does_not_allow_arbitrary_provider_parameters(case_data):
    user, _, _, case = case_data
    response = client_for(user).post(f'/api/internal/commerce/aftersales/cases/{case.source_key}/',
        {'url': 'https://example.invalid'}, format='json')
    assert response.status_code == 400


def test_endpoint_uses_outbound_warehouse_and_repeated_query_is_idempotent(case_data):
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    from apps.sales_management.aftersales_models import ReturnAllocation
    user, warehouse, order, case = case_data
    authorize(user, warehouse)
    OrderWarehouseLookup.objects.create(order=order, warehouse=warehouse, status='matched',
        snapshot={'packages': [{'shipped_at_utc': '2026-09-01T00:00:00Z'}]})
    case.tracking_no = 'REVERSE'
    case.save()
    value = receipt(order, warehouse, quantity=2)
    value.update(tracking_no='REVERSE', received_at=None)
    client = client_for(user)
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient') as factory:
        factory.return_value.fetch_return_detail.return_value = value
        for _ in range(2):
            response = client.post(f'/api/internal/commerce/aftersales/cases/{case.source_key}/', {}, format='json')
            assert response.status_code == 200
            assert response.json()['data']['status'] == 'matched'
    case.refresh_from_db()
    assert case.warehouse_id == warehouse.pk and case.return_status == 'arrived'
    assert WarehouseReturnReceipt.objects.count() == 1
    assert ReturnAllocation.objects.get(case=case).quantity == 2


def test_endpoint_blocks_missing_outbound_before_calling_warehouse(case_data):
    user, warehouse, _, case = case_data
    authorize(user, warehouse)
    case.tracking_no = 'REVERSE'
    case.save()
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient') as factory:
        response = client_for(user).post(f'/api/internal/commerce/aftersales/cases/{case.source_key}/', {}, format='json')
    assert response.status_code == 400
    assert '实际出库仓库' in response.json()['message']
    factory.assert_not_called()
    assert not WarehouseReturnReceipt.objects.exists()


def test_glink_batch_binds_each_asn_and_rejects_duplicates():
    from types import SimpleNamespace as Obj
    from apps.sales_management.return_lookup import glink_returns
    config = Obj(environment='pilot', platform_config={'customer_code': 'TEST'})
    auth = Obj(provider='best_ecapi', integration_config=config, integration_config_id=1,
               external_warehouse_code='WH', warehouse_id=1, external_warehouse_region='PH')
    cases = [Obj(pk=i, warehouse_return_no=f'ASN{i}', tracking_no='', expectation_reviewed=True) for i in (1, 2)]
    records = [dict(customerCode='TEST', warehouseCode='WH', asnType='RETURN', asnNumber=f'ASN{i}',
                    stage='COMPLETED', putawayStage='COMPLETED', putawayTime='2026-09-01T10:00:00Z',
                    asnLineItems=[{'sku':'TEST', 'putawayedQuantity':i}]) for i in (2, 1)]
    with (patch('apps.permissions.ui_p6_scopes.integration_values_allowed', return_value=True),
          patch('apps.integrations.warehouse_api_service.execute_operation') as call):
        call.return_value = {'data': {'asnInfoList': records, 'total': 2}}
        records[0]['trackingNumber'] = 'REV-2'
        result = glink_returns(None, auth, cases)
        assert result[2]['tracking_no'] == 'REV-2'
        assert call.call_count == 1
        assert result[2]['lines'][0]['received_quantity'] == 2
        assert result[1]['return_no'] == 'ASN1'
        cases[1].tracking_no = 'DIFFERENT'
        with pytest.raises(ValidationError):
            glink_returns(None, auth, cases)
        cases[1].tracking_no = ''
        records[0] = records[1]
        with pytest.raises(ValidationError):
            glink_returns(None, auth, cases)
        cases[0].tracking_no = 'RT'
        cases[0].warehouse_return_no = ''
        records[0]['trackingNumber'] = 'RT'
        call.side_effect = [{'data':{'asnInfoList':records[:1]}}, {'data':{'asnInfoList':records[:1], 'total':1}}]
        assert glink_returns(None, auth, cases[:1])[1]['tracking_no'] == 'RT'


def test_independent_warehouse_schedules_and_revocation(case_data):
    from apps.sales_management.aftersales_models import AftersalesSyncSettings
    user, warehouse, _, _ = case_data
    other = WarehouseMaster.objects.create(tenant=user.tenant, code='OTHER', name='Other',
                                            country_code=warehouse.country_code)
    auths = [authorize(user, wh) for wh in (warehouse, other)]
    client = client_for(user)
    url = '/api/internal/commerce/aftersales/settings/'
    with patch('apps.permissions.ui_p6_scopes.integration_values_allowed', return_value=True):
        assert len(client.get(url).data['data']['options']) == 2
        for i, auth in enumerate(auths):
            payload = {'authorization_id': auth.pk, 'expected_version': 0, 'interval_minutes': 60 + i, 'is_enabled': False}
            assert client.patch(url, payload, format='json').status_code == 200
        payload.update(expected_version=1, is_enabled=True)
        assert client.patch(url, payload, format='json').status_code == 200
    rows = AftersalesSyncSettings.objects.order_by('authorization_id')
    assert list(rows.values_list('interval_minutes', 'is_enabled')) == [(60, False), (61, True)]
    with patch('apps.permissions.ui_p6_scopes.integration_values_allowed', return_value=False):
        assert client.get(url).data['data']['options'] == []
        assert client.patch(url, dict(payload, expected_version=2), format='json').status_code == 400


def test_scheduled_receipt_posts_once(case_data):
    from apps.finance.models import WarehouseCostPosting
    from apps.sales_management.aftersales_models import AftersalesSyncSettings
    from apps.sales_management.tasks import synchronize_aftersales
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    user, warehouse, order, case = case_data
    from apps.permissions.models import Role, UserRole
    setting = AftersalesSyncSettings.objects.create(tenant=user.tenant, authorization=authorize(user, warehouse),
                                                   requested_by=user, is_enabled=True)
    case.warehouse = warehouse
    case.tracking_no = 'REVERSE'
    case.save()
    OrderWarehouseLookup.objects.create(order=order, warehouse=warehouse, status='matched',
        snapshot={'packages': [{'shipped_at_utc': '2026-08-10T10:00:00Z'}]})
    value = receipt(order, warehouse, quantity=2)
    value['tracking_no'] = 'REVERSE'
    with patch('apps.sales_management.return_lookup.JifengWmsReadonlyClient') as factory:
        fetch = factory.return_value.fetch_return_detail
        fetch.return_value = value
        assert synchronize_aftersales.run(setting.pk, scheduled=True)['failed'] == 1
        fetch.assert_not_called()
        role = Role.objects.create(tenant=user.tenant, code='integration_admin', name='Test API admin')
        UserRole.objects.create(tenant=user.tenant, user=user, role=role)
        setting.next_run_at = None
        setting.save(update_fields=['next_run_at'])
        result = synchronize_aftersales.run(setting.pk, scheduled=True)
        assert result['status'] == 'finished' and result['received_documents'] == 1
        assert synchronize_aftersales.run(setting.pk, scheduled=True)['status'] == 'not_due'
        assert fetch.call_count == 1
    case.refresh_from_db()
    assert case.return_status == 'received' and case.allocations.count() == 1
    credit = WarehouseCostPosting.objects.get(order=order, event='return', void=False)
    assert credit.amount is None and credit.evidence['status'] == 'pending'
