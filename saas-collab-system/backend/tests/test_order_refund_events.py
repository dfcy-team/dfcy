from datetime import timedelta
import pytest
from django.db.models.query import QuerySet
from apps.commerce.models import SalesOrder, RefundReturn
from apps.sales_management.order_presentation import factual_events
from tests.test_order_warehouse_lookup import setup_order
from tests.test_unified_order_state import refund
from tests.test_sales_management import NOW, client_for, create_scope

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('platform,raw,normalized,confirmed', [
    ('shopee', 'ACCEPTED', 'accepted', True),
    ('shopee', 'PROCESSING', 'processing', False),
    ('shopee', 'CLOSED', 'closed', False),
    ('shopee', 'CANCELLED', 'cancelled', False),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_COMPLETE', 'completed', True),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_SUCCESS', 'processing', False),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_CANCEL', 'cancelled', False),
    ('lazada', 'REFUND_SUCCESS', 'refund_success', True),
    ('lazada', 'REFUND_PENDING', 'refund_pending', False),
    ('lazada', 'BUYER_RETURN_ITEM', 'buyer_return_item', False),
])
def test_platform_refund_request_and_confirmation_without_fabricated_time(
        setup_order, platform, raw, normalized, confirmed):
    order, _, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type=platform)
    record = refund(order, raw_status=raw, normalized_status=normalized,
                    requested_at_utc=NOW, updated_at_utc=NOW + timedelta(days=3), refund_amount=100)
    events = factual_events(order)
    requests = [event for event in events if event['title'] == '退款申请']
    assert len(requests) == 1 and requests[0]['event_at'] == NOW
    assert record.external_return_id in requests[0]['source']
    confirmations = [event for event in events if event['title'] == '平台确认退款']
    assert len(confirmations) == int(confirmed)
    if confirmed:
        assert confirmations[0]['event_at'] is None
        assert confirmations[0]['time_note'] == '准确退款完成时间未提供'
        assert record.external_return_id in confirmations[0]['source']
    record.refresh_from_db()
    assert record.completed_at_utc is None and record.normalized_status == normalized


def test_exact_completion_time_is_preserved_and_multiple_returns_have_distinct_ids(setup_order):
    order, _, _ = setup_order
    refund(order, normalized_status='completed', refund_amount=20, completed_at_utc=NOW + timedelta(hours=2))
    refund(order, normalized_status='completed', refund_amount=30, completed_at_utc=NOW + timedelta(hours=3))
    confirmations = [event for event in factual_events(order) if event['title'] == '平台确认退款']
    assert {event['event_at'] for event in confirmations} == {NOW + timedelta(hours=2), NOW + timedelta(hours=3)}
    assert len({event['id'] for event in confirmations}) == 2
    assert all(not event.get('time_note') for event in confirmations)


def test_invalid_refund_dimensions_do_not_leak_events(setup_order):
    order, _, _ = setup_order
    record = refund(order, normalized_status='completed', refund_amount=100)
    tenant, _, _, _ = create_scope('refund-events-foreign')
    QuerySet.update(RefundReturn.objects.filter(pk=record.pk), tenant=tenant)
    assert not any(event['title'] in ['退款申请', '平台确认退款'] for event in factual_events(order))


def test_events_api_sorts_undated_separately_and_retains_pickup_history(setup_order):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='shopee')
    SalesOrder.objects.filter(pk=order.pk).update(source_details={'platform_pickup_at_utc': NOW.isoformat()})
    record = refund(order, raw_status='ACCEPTED', normalized_status='accepted', refund_amount=100,
                    requested_at_utc=NOW + timedelta(hours=1), updated_at_utc=NOW + timedelta(days=4))
    response = client_for(actor).get('/api/internal/commerce/orders/'+str(order.pk)+'/events/')
    assert response.status_code == 200
    data = response.json()['data']
    assert data['events'][0]['title'] == '平台确认退款' and data['events'][0]['event_at'] is None
    assert '准确退款完成时间未提供' == data['events'][0]['time_note']
    assert any(event['title'] == '平台揽收' for event in data['events'])
    dated = [event['event_at'] for event in data['events'] if event['event_at']]
    assert dated == sorted(dated, reverse=True)
    assert '更新时间' in data['message']
    assert len({event['id'] for event in data['events']}) == len(data['events'])
    assert data['count'] == len(data['events'])


def test_refund_events_remain_accessible_across_pages_without_duplicates(setup_order):
    order, actor, _ = setup_order
    for i in range(51):
        refund(order, normalized_status='completed', refund_amount=1,
               requested_at_utc=NOW + timedelta(seconds=i))
    client = client_for(actor)
    first = client.get('/api/internal/commerce/orders/'+str(order.pk)+'/events/').json()['data']
    second = client.get('/api/internal/commerce/orders/'+str(order.pk)+'/events/', {'page': 2}).json()['data']
    assert first['has_more'] and not second['has_more']
    ids = [event['id'] for page in [first, second] for event in page['events']]
    assert len(ids) == len(set(ids)) == first['count']
