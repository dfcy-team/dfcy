from datetime import timedelta
from unittest.mock import patch

import pytest

from apps.integrations.models import MarketplaceStoreAuthorization, WebhookEvent
from tests.test_aftersales_event_api import make_event
from tests.test_order_warehouse_lookup import setup_order
from tests.test_sales_management import NOW, client_for

pytestmark = pytest.mark.django_db


def read_events(order, actor, platform, page=1):
    with patch.object(MarketplaceStoreAuthorization.objects, 'filter') as accounts:
        accounts.return_value.values_list.return_value = [(platform, 'PH', '42')]
        response = client_for(actor).get(
            f'/api/internal/commerce/orders/{order.pk}/events/?page={page}')
    assert response.status_code == 200
    return response.json()['data']


def test_communication_is_excluded_before_count_and_pagination_but_stays_archived(setup_order):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='lazada')
    common = dict(platform='lazada', external_shop_id='lazada_ph:42')
    history = [make_event(order, f'communication-{i:03}', **common,
        event_type='lazada.return_history', order_status='HISTORY_RECORD',
        event_at=NOW + timedelta(days=1, minutes=i)) for i in range(151)]
    business = [make_event(order, f'business-{i:03}', **common,
        event_type='lazada.return_status', order_status='REFUND_SUCCESS',
        source_kind='webhook', signature_status='valid',
        event_at=NOW + timedelta(minutes=i)) for i in range(105)]
    WebhookEvent.objects.bulk_create(history + business)
    archived = list(WebhookEvent.objects.filter(event_id__startswith='communication-')
        .order_by('event_id').values_list('event_id', 'event_at', 'order_status'))
    pages = [read_events(order, actor, 'lazada', page) for page in [1, 2]]
    events = [event for page in pages for event in page['events']]
    assert not any(event.get('event_type') == 'lazada.return_history' for event in events)
    assert pages[0]['count'] == pages[1]['count'] == len(events)
    assert pages[0]['has_more'] and not pages[1]['has_more']
    assert [event['id'] for event in events if event['id'].startswith('business-')] == [
        f'business-{i:03}' for i in reversed(range(105))]
    assert list(WebhookEvent.objects.filter(event_id__startswith='communication-')
        .order_by('event_id').values_list('event_id', 'event_at', 'order_status')) == archived


@pytest.mark.parametrize('platform,kind,status,title', [
    ('shopee', 'shopee.return_status', 'PROCESSING', '售后审核通过'),
    ('tiktok', 'tiktok.return_history:SYSTEM', 'REFUND_SUCCESS', '退款成功'),
    ('lazada', 'lazada.return_status', 'REFUND_SUCCESS', '退款成功（商品行）'),
])
def test_business_nodes_and_exact_time_survive_for_each_platform(
        setup_order, platform, kind, status, title):
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type=platform)
    options = dict(platform=platform, event_type=kind, order_status=status,
        external_shop_id='lazada_ph:42' if platform == 'lazada' else '42')
    if platform != 'tiktok':
        options.update(source_kind='webhook', signature_status='valid')
    make_event(order, 'business-node', **options).save()
    shown = next(event for event in read_events(order, actor, platform)['events']
        if event['id'] == 'business-node')
    assert shown['title'] == title
    from django.utils.dateparse import parse_datetime
    assert parse_datetime(shown['event_at']) == NOW
