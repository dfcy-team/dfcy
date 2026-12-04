import hashlib
import hmac
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest
from django.test import RequestFactory
from apps.integrations import marketplace_order_push, shopee_order_push_views
from apps.integrations.aftersales_events import parse_shopee_returns, present_aftersales_event, event_stage
from apps.integrations.aftersales_history import _record


def shopee_body(**overrides):
    data = {'shop_id': 42, 'code': 29, 'timestamp': 1790000099, 'data': {
        'order_sn': 'order-1', 'return_sn': 'return-1', 'updated_values': [
            {'update_field': 'return_status', 'old_value': 'PROCESSING', 'new_value': 'ACCEPTED', 'update_time': 1790000001},
            {'update_field': 'logistics_status', 'old_value': 'A', 'new_value': 'B', 'update_time': 1790000002}]}}
    data.update(overrides)
    return json.dumps(data).encode()


def marketplace_body(platform, **overrides):
    if platform == 'tiktok':
        value = {'type': 12, 'shop_id': 'shop-1', 'timestamp': 1790000099,
            'data': {'order_id': 'order-1', 'return_id': 'return-1', 'return_role': 'SYSTEM',
                'return_type': 'REFUND', 'return_status': 'RETURN_OR_REFUND_REQUEST_COMPLETE', 'update_time': 1790000001}}
    else:
        value = {'message_type': 10, 'seller_id': 'shop-1', 'site': 'lazada_ph', 'timestamp': 1790000099,
            'data': {'trade_order_id': 'order-1', 'trade_order_line_id': 'line-1',
                'reverse_order_id': 'return-1', 'reverse_order_line_id': 'reverse-line-1',
                'reverse_status': 'REFUND_SUCCESS', 'status_update_time': 1790000001}}
    value.update(overrides)
    return json.dumps(value).encode()


@pytest.mark.parametrize('platform', ['tiktok', 'lazada'])
def test_official_aftersales_message_uses_business_event_time(platform):
    event = marketplace_order_push.parse_event(platform, marketplace_body(platform))
    assert event['kind'] == 'return_status'
    assert event['return_sn'] == 'return-1'
    assert event['event_at'].timestamp() == 1790000001
    assert event['sent_at'].timestamp() == 1790000099


def test_shopee_field_events_have_distinct_times_and_ids():
    rows = parse_shopee_returns(shopee_body())
    assert [row['event_at'].timestamp() for row in rows] == [1790000001, 1790000002]
    assert len({row['event_key'] for row in rows}) == 2
    assert rows[0]['event_key'] == parse_shopee_returns(shopee_body(timestamp=1790009999))[0]['event_key']


@pytest.mark.parametrize('platform', ['tiktok', 'lazada'])
def test_retries_do_not_duplicate_events_and_returns_remain_distinct(platform):
    first = marketplace_order_push.parse_event(platform, marketplace_body(platform))
    retry = marketplace_order_push.parse_event(platform, marketplace_body(platform, timestamp=1790009999))
    assert first['event_key'] == retry['event_key']
    payload = json.loads(marketplace_body(platform))
    payload['data']['return_id' if platform == 'tiktok' else 'reverse_order_id'] = 'return-2'
    assert marketplace_order_push.parse_event(platform, json.dumps(payload).encode())['event_key'] != first['event_key']


def test_lazada_return_line_identity_is_not_collapsed():
    payload = json.loads(marketplace_body('lazada'))
    first = marketplace_order_push.parse_event('lazada', json.dumps(payload).encode())
    payload['data']['reverse_order_line_id'] = 'reverse-line-2'
    assert marketplace_order_push.parse_event('lazada', json.dumps(payload).encode())['event_key'] != first['event_key']


@pytest.mark.parametrize('value', [None, 0, True, '1790000001', -1])
def test_shopee_missing_event_time_is_not_replaced_by_sent_time(value):
    payload = json.loads(shopee_body())
    payload['data']['updated_values'][0]['update_time'] = value
    with pytest.raises(ValueError):
        parse_shopee_returns(json.dumps(payload).encode())


def test_shopee_limits_field_batch_to_32():
    payload = json.loads(shopee_body())
    payload['data']['updated_values'] *= 17
    with pytest.raises(ValueError):
        parse_shopee_returns(json.dumps(payload).encode())


@pytest.mark.parametrize('platform,status,kind,expected', [
    ('shopee', 'ACCEPTED', 'shopee.return_status', 'confirmed'),
    ('shopee', 'ACCEPTED', 'shopee.logistics_status', None),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_SUCCESS', 'tiktok.return_status', 'confirmed'),
    ('tiktok', 'RETURN_OR_REFUND_REQUEST_COMPLETE', 'tiktok.return_status', 'succeeded'),
    ('tiktok', 'ORDER_REFUND', 'tiktok.return_history:SELLER', 'confirmed'),
    ('tiktok', 'ORDER_REFUND', 'tiktok.return_history:BUYER', 'requested'),
    ('lazada', 'REFUND_PENDING', 'lazada.return_status', 'approved'),
    ('lazada', 'RTM_RECEIVE_ITEM', 'lazada.return_status', None),
    ('lazada', 'REFUND_SUCCESS', 'lazada.return_status', 'succeeded'),
    ('lazada', 'REFUND_SUCCESS', 'lazada.order_line_status', None),
])
def test_stage_is_bound_to_the_actual_provider_message(platform, status, kind, expected):
    assert event_stage(platform, status, kind) == expected


def test_history_creation_time_is_not_latest_return_update_time():
    row = _record('tiktok', 'shop-1', 'order-1', 'return-1', {'event': 'REFUND_SUCCESS',
        'role': 'SYSTEM', 'create_time': 1790000001, 'update_time': 1799999999})
    assert row['event_at'].timestamp() == 1790000001
    with pytest.raises(ValueError):
        _record('tiktok', 'shop-1', 'order-1', 'return-1', {'event': 'REFUND_SUCCESS', 'role': 'SYSTEM', 'update_time': 1799999999})


def test_lazada_history_without_action_code_does_not_prove_refund():
    event = _record('lazada', 'lazada_ph:shop-1', 'order-1', 'return-1',
        {'time': 1790000001123, 'operator': 'System', 'reverse_status': 'REFUND_SUCCESS'})
    assert event['event_at'].microsecond == 123000
    assert event['status'] == 'HISTORY_RECORD'
    assert event_stage('lazada', event['status'], event['event_type']) is None


def test_presentation_preserves_source_and_return_identity():
    row = SimpleNamespace(platform='tiktok', source_kind='readonly_api', external_return_id='return-1',
        order_status='REFUND_SUCCESS', event_type='tiktok.return_history:SYSTEM', event_id='key',
        event_at=datetime(2026, 1, 1, tzinfo=timezone.utc), received_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    result = present_aftersales_event(row)
    assert result['title'] == '退款成功'
    assert result['event_at'] == row.event_at
    assert result['time_source'] == 'provider_action_record'
    assert result['return_id'] == 'return-1'
    assert '只读接口' in result['source']


def test_signed_shopee_returns_archive_each_change_without_platform_calls():
    body = shopee_body()
    url, secret = 'https://example.invalid/callback', 'test-secret'
    options = {'order_push_enabled': False, 'aftersales_push_enabled': True, 'order_push_callback_url': url}
    config = SimpleNamespace(pk=17, tenant_id=4, platform_config=options, credential_id='test-ref', status='active')
    signature = hmac.new(secret.encode(), url.encode() + b'|' + body, hashlib.sha256).hexdigest()
    with patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, 'filter') as configs, \
         patch.object(shopee_order_push_views.PlatformIntegrationConfig.objects, 'select_for_update') as locked, \
         patch.object(shopee_order_push_views, 'marketplace_authorization_api_type', return_value='marketplace'), \
         patch.object(shopee_order_push_views, 'get_custody_backend') as custody, \
         patch.object(shopee_order_push_views, '_active_account', return_value=SimpleNamespace(store_id=8)), \
         patch.object(shopee_order_push_views.WebhookEvent.objects, 'get_or_create') as save, \
         patch.object(shopee_order_push_views, 'archive_webhook_payload') as archive, \
         patch.object(shopee_order_push_views.transaction, 'atomic', return_value=nullcontext()):
        configs.return_value.first.return_value = config
        locked.return_value.get.return_value = config
        custody.return_value.retrieve_secret.return_value = secret
        save.return_value = (SimpleNamespace(pk=99), True)
        response = shopee_order_push_views.receive(RequestFactory().generic('POST', '/callback',
            data=body, content_type='application/json', HTTP_AUTHORIZATION=signature), 17)
    assert response.status_code == 204
    assert save.call_count == 2 and archive.call_count == 2
    assert all(call.kwargs['tenant_id'] == 4 for call in save.call_args_list)
    assert all(call.kwargs['defaults']['external_return_id'] == 'return-1' for call in save.call_args_list)
