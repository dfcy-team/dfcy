"""Shopee's documented ACCEPTED terminal state is not PROCESSING."""
import pytest
from django.db.models.query import QuerySet
from apps.commerce.models import SalesOrder, RefundReturn
from apps.sales_management.order_status import annotate_order_states
from tests.test_order_warehouse_lookup import setup_order
from tests.test_unified_order_state import refund, state
from tests.test_sales_management import client_for

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('platform,raw,normalized,amount,physical,expected', [
    ('shopee', 'ACCEPTED', 'accepted', 100, False, 'refunded'),
    ('shopee', 'ACCEPTED', 'accepted', 100, True, 'refunded'),
    ('shopee', 'accepted', 'accepted', 40, True, 'partially_refunded'),
    ('shopee', 'ACCEPTED', 'accepted', 0, False, 'needs_review'),
    ('shopee', 'PROCESSING', 'processing', 100, True, 'returning'),
    ('shopee', 'REQUESTED', 'requested', 100, False, 'refunding'),
    ('shopee', 'CLOSED', 'closed', 100, True, 'needs_review'),
    ('shopee', 'CANCELLED', 'cancelled', 100, False, 'completed'),
    ('tiktok', 'ACCEPTED', 'accepted', 100, True, 'returning'),
    ('lazada', 'ACCEPTED', 'accepted', 100, False, 'refunding'),
    ('shopee', 'PROCESSING', 'completed', 100, False, 'refunded'),
    ('lazada', 'REFUND_SUCCESS', 'refund_success', 100, True, 'refunded'),
    ('lazada', 'REFUND_SUCCESS', 'refund_success', 40, True, 'partially_refunded'),
    ('lazada', 'REFUND_SUCCESS', 'refund_success', 0, True, 'needs_review'),
    ('lazada', 'REFUND_PENDING', 'refund_pending', 100, True, 'refunding'),
    ('lazada', 'BUYER_RETURN_ITEM', 'buyer_return_item', 100, True, 'returning'),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_SUCCESS', 'processing', 100, True, 'refunding'),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_COMPLETE', 'completed', 100, True, 'refunded'),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_COMPLETE', 'completed', 40, True, 'partially_refunded'),
    ('shopee', 'REFUND_SUCCESS', 'refund_success', 100, True, 'completed'),
])
def test_provider_completion_and_filter_summary_agree(
        setup_order, platform, raw, normalized, amount, physical, expected):
    order, _, _ = setup_order
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED', order_total_amount=100)
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type=platform)
    record = refund(order, raw_status=raw, normalized_status=normalized,
                    refund_amount=amount, requires_physical_return=physical)
    assert state(order).order_state == expected
    record.refresh_from_db()
    assert record.raw_status == raw and record.normalized_status == normalized
    assert record.completed_at_utc is None


def test_accepted_currency_mismatch_does_not_invent_refund(setup_order):
    order, _, _ = setup_order
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED', order_total_amount=100)
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='shopee')
    record = refund(order, raw_status='ACCEPTED', normalized_status='accepted', refund_amount=100)
    QuerySet.update(RefundReturn.objects.filter(pk=record.pk), currency='USD' if order.currency != 'USD' else 'PHP')
    assert state(order).order_state == 'needs_review'


def test_multiple_terminal_refunds_sum_once_but_other_active_case_remains_active(setup_order):
    order, _, _ = setup_order
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED', order_total_amount=100)
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='shopee')
    refund(order, raw_status='ACCEPTED', normalized_status='accepted', refund_amount=40)
    assert state(order).order_state == 'partially_refunded'
    active = refund(order, raw_status='PROCESSING', normalized_status='processing', refund_amount=60)
    assert state(order).order_state == 'refunding'
    RefundReturn.objects.filter(pk=active.pk).update(raw_status='ACCEPTED', normalized_status='accepted')
    assert state(order).order_state == 'refunded'


def test_formal_list_and_detail_use_the_same_read_only_status(setup_order):
    order, actor, _ = setup_order
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='COMPLETED', order_total_amount=100)
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='shopee')
    refund(order, raw_status='ACCEPTED', normalized_status='accepted', refund_amount=100)
    params = {'unified_status': 'true', 'presentation': 'workspace', 'include_summary': 'false',
              'workspace_summary': 'false', 'status': 'refunded'}
    response = client_for(actor).get('/api/internal/commerce/orders/', params)
    assert response.status_code == 200
    data = response.json()['data']
    assert data['count'] == 1 and data['results'][0]['normalized_status'] == 'refunded'
    response = client_for(actor).get('/api/internal/commerce/orders/'+str(order.pk)+'/', {'unified_status': 'true'})
    assert response.status_code == 200 and response.json()['data']['normalized_status'] == 'refunded'


def test_lazada_mixed_pending_and_returning_cases_are_not_refunded(setup_order):
    order, _, _ = setup_order
    SalesOrder.objects.filter(pk=order.pk).update(raw_status='RETURNED', order_total_amount=100)
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='lazada')
    refund(order, raw_status='REFUND_PENDING', normalized_status='refund_pending',
           refund_amount=70, requires_physical_return=True)
    refund(order, raw_status='BUYER_RETURN_ITEM', normalized_status='buyer_return_item',
           refund_amount=30, requires_physical_return=True)
    assert state(order).order_state == 'returning'
