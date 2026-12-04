from datetime import timedelta
from unittest.mock import patch
import pytest
from django.db import connection
from apps.integrations.models import MarketplaceStoreAuthorization, WebhookEvent
from tests.test_order_warehouse_lookup import setup_order
from tests.test_unified_order_state import refund
from tests.test_sales_management import NOW, client_for

pytestmark = pytest.mark.django_db


def make_event(order, key, **kwargs):
    values = dict(tenant_id=order.tenant_id, platform='tiktok', external_shop_id='42',
        external_order_id=order.external_order_id, external_return_id='return-1', event_id=key,
        event_type='tiktok.return_history:SYSTEM', order_status='REFUND_SUCCESS',
        source_kind='readonly_api', signature_status='not_configured', processing_status='processed',
        payload_hash='a' * 64, event_at=NOW)
    values.update(kwargs)
    return WebhookEvent(**values)


def api(order, actor, page=1):
    with patch.object(MarketplaceStoreAuthorization.objects, 'filter') as accounts:
        accounts.return_value.values_list.return_value = [('tiktok', 'PH', '42')]
        response = client_for(actor).get(f'/api/internal/commerce/orders/{order.pk}/events/?page={page}')
    assert response.status_code == 200
    return response.json()['data']


def test_event_api_separates_signature_provenance_and_shop_scope(setup_order):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='tiktok')
    WebhookEvent.objects.bulk_create([
        make_event(order, 'trusted'),
        make_event(order, 'wrong-shop', external_shop_id='43'),
        make_event(order, 'unsigned-push', source_kind='webhook'),
        make_event(order, 'incorrect-api-signature', signature_status='valid'),
        make_event(order, 'fake-order-api', event_type='tiktok.order_status'),
    ])
    events = api(order, actor)['events']
    ids = {row['id'] for row in events}
    assert 'trusted' in ids
    assert not ids.intersection({'wrong-shop', 'unsigned-push', 'incorrect-api-signature', 'fake-order-api'})
    assert next(row for row in events if row['id'] == 'trusted')['title'] == '退款成功'


def test_proven_refund_time_replaces_only_matching_missing_time_node(setup_order):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='tiktok')
    case = refund(order, normalized_status='completed', raw_status='RETURN_OR_REFUND_REQUEST_COMPLETE', refund_amount=20)
    other = refund(order, normalized_status='completed', raw_status='RETURN_OR_REFUND_REQUEST_COMPLETE', refund_amount=30)
    make_event(order, 'confirmed', external_return_id=case.external_return_id).save()
    events = api(order, actor)['events']
    assert next(row for row in events if row['id'] == 'confirmed')['event_at'] is not None
    unknown = [row for row in events if row.get('time_note') == '准确退款完成时间未提供']
    assert len(unknown) == 1 and other.external_return_id in unknown[0]['source']


def test_second_page_merges_facts_without_reloading_first_200_events(setup_order):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='tiktok')
    WebhookEvent.objects.bulk_create([make_event(order, f'event-{i:03}', event_at=NOW + timedelta(minutes=i)) for i in range(223)])
    queries = []
    def record(execute, sql, params, many, context):
        queries.append(sql)
        return execute(sql, params, many, context)
    with connection.execute_wrapper(record):
        second = api(order, actor, page=2)
    pages = [api(order, actor), second, api(order, actor, page=3)]
    events = [e for p in pages for e in p['events']]
    assert len(events) == len({e['id'] for e in events}) == pages[0]['count']
    assert [e['id'] for e in events if e['id'].startswith('event-')] == [f'event-{i:03}' for i in reversed(range(223))]
    sql = [q for q in queries if 'integrations_webhookevent' in q and 'ORDER BY' in q]
    assert any('OFFSET' in q and 'LIMIT 10' in q for q in sql), sql
    assert all('LIMIT 200' not in q for q in sql)
