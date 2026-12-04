from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.http import QueryDict

from apps.commerce.models import SalesOrder
from apps.reports.export_services import _apply_filters
from apps.sales_management.order_status import filter_order_state
from apps.sales_management.views import _apply_dimensions, filtered_order_records
from tests.test_order_warehouse_lookup import setup_order
from tests.test_sales_management import create_order, client_for
from tests.test_unified_order_state import refund

pytestmark = pytest.mark.django_db


def request(actor, values):
    params = QueryDict('', mutable=True)
    for key, value in values.items():
        params[key] = ','.join(value) if isinstance(value, list) else str(value)
    return SimpleNamespace(user=actor, query_params=params)


def examples(order):
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='UNPAID', normalized_status='confirmed')
    shipped = create_order(order.tenant, order.store, 'mixed-shipped')
    SalesOrder.objects.filter(pk=shipped.pk).update(raw_status='SHIPPED')
    refunded = create_order(order.tenant, order.store, 'mixed-refunded')
    refund(refunded, normalized_status='completed', refund_amount=100)
    return shipped, refunded


def test_multi_state_filter_is_union_and_preserves_refund_precedence(setup_order):
    order, _, _ = setup_order
    shipped, refunded = examples(order)
    scope = SalesOrder.objects.filter(tenant=order.tenant)
    selected = filter_order_state(scope, ['unpaid', 'refunded', 'unpaid'])
    assert set(selected.values_list('pk', flat=True)) == {order.pk, refunded.pk}
    assert shipped.pk not in selected.values_list('pk', flat=True)
    assert not selected.filter(pk=refunded.pk, order_state='completed').exists()


@pytest.mark.parametrize('regions', [False, True])
def test_country_multistatus_search_and_export_select_same_orders(setup_order, regions):
    order, actor, _ = setup_order
    _, refunded = examples(order)
    # A missing order country uses the same store-country fallback as the list.
    SalesOrder.objects.filter(pk=order.pk).update(region='')
    filters = {'order_statuses': ['unpaid', 'refunded'], 'unified_status': 'true',
        'region': 'PH', 'include_summary': 'false', 'currency_basis': 'CNY'}
    scope = SalesOrder.objects.filter(tenant=order.tenant)
    req = request(actor, filters)
    listed = filtered_order_records(req, _apply_dimensions(scope, req, date_field='created_at_utc'))
    if regions:
        filters.pop('region')
        filters['regions'] = ['PH']
    exported = _apply_filters(scope, 'sales_details', filters, user=actor)
    assert set(exported.values_list('pk', flat=True)) == set(listed.values_list('pk', flat=True)) == {order.pk, refunded.pk}
    assert not _apply_filters(scope, 'sales_details', {**filters, 'region': 'TH'}, user=actor).exists()


def test_export_reuses_exact_order_search_and_keeps_tenant_scope(setup_order):
    order, actor, _ = setup_order
    examples(order)
    scope = SalesOrder.objects.filter(tenant=order.tenant, pk=order.pk)
    filters = {'external_order_id': order.external_order_id, 'order_exact': 'true',
        'order_statuses': ['unpaid', 'completed'], 'unified_status': 'true'}
    assert list(_apply_filters(scope, 'sales_details', filters, user=actor).values_list('pk', flat=True)) == [order.pk]
    assert not _apply_filters(scope, 'sales_details', {**filters, 'external_order_id': 'missing'}, user=actor).exists()


def test_unknown_state_is_reported_before_export_creation(setup_order):
    _, actor, _ = setup_order
    result = client_for(actor).post('/api/internal/sales-management/exports/',
        {'filters': {'order_statuses': ['unpaid', 'invalid'], 'unified_status': 'true'}}, format='json')
    assert 400 <= result.status_code < 500


def test_old_page_controls_do_not_reject_current_export_and_row_limit_stays(setup_order, monkeypatch):
    order, actor, _ = setup_order
    with patch('apps.reports.export_services._write_sales_export') as writer:
        result = client_for(actor).post('/api/internal/sales-management/exports/',
            {'filters': {'include_summary': 'false', 'currency_basis': 'CNY', 'store_ids': [order.store_id]}}, format='json')
        assert result.status_code == 201, result.data
        writer.assert_called_once()
    monkeypatch.setattr('apps.reports.export_services.MAX_EXPORT_ROWS', 0)
    with patch('apps.reports.export_services._write_sales_export') as writer:
        result = client_for(actor).post('/api/internal/sales-management/exports/',
            {'filters': {'store_ids': [order.store_id]}}, format='json')
        assert result.status_code == 201, result.data
        assert result.data['data']['status'] == 'rejected'
        writer.assert_not_called()
