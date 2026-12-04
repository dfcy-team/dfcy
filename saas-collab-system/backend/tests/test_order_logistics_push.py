import json
from types import SimpleNamespace

import pytest

from apps.integrations.order_logistics_events import parse_extra_events, present_operational_event
from tests.test_order_warehouse_lookup import setup_order


def body(platform, **data):
    payload = {'timestamp': 1790000100, 'data': data}
    if platform == 'shopee':
        payload.update(code=4, shop_id=42)
    elif platform == 'lazada':
        payload.update(message_type=14, seller_id='42', site='lazada_ph')
    else:
        payload.update(type=4, shop_id='42')
    return payload


def parse(platform, value):
    return parse_extra_events(platform, json.dumps(value).encode())


def test_shopee_tracking_time_is_unknown_and_delivery_retry_is_deduplicated():
    value = body('shopee', ordersn='order', package_number='package', tracking_no='tracking')
    first = parse('shopee', value)[0]
    value['timestamp'] += 100
    second = parse('shopee', value)[0]
    assert first['event_at'] is None
    assert first['event_key'] == second['event_key']
    assert first['tracking_number'] == 'tracking'


def test_lazada_package_event_uses_status_time_and_retains_package_identity():
    value = body('lazada', trade_order_id='order', fulfillment_package_id='package',
        status='DELIVERED', status_update_time=1790000001)
    first = parse('lazada', value)[0]
    assert first['event_at'].timestamp() == 1790000001
    value['data']['fulfillment_package_id'] = 'other-package'
    assert parse('lazada', value)[0]['event_key'] != first['event_key']


def test_tiktok_package_message_is_scoped_to_each_order_without_duplicate_retries():
    value = body('tiktok', sc_type='COMBINE', update_time=1790000001,
        package_list=[{'package_id': 'package', 'order_id_list': ['first', 'second']}])
    first = parse('tiktok', value)
    assert [r['order_sn'] for r in first] == ['first', 'second']
    assert all(r['event_at'].timestamp() == 1790000001 for r in first)
    assert len({r['event_key'] for r in first}) == 2
    value['timestamp'] += 100
    assert [r['event_key'] for r in parse('tiktok', value)] == [r['event_key'] for r in first]


@pytest.mark.parametrize('count', [0, 33])
def test_package_batches_are_bounded(count):
    value = body('tiktok', sc_type='COMBINE', update_time=1790000001,
        package_list=[{'package_id': 'package', 'order_id_list': ['order']}] * count)
    with pytest.raises(ValueError):
        parse('tiktok', value)


@pytest.mark.parametrize('status,known', [('CANCELLATION_REQUEST_PENDING', True),
    ('CANCELLATION_REQUEST_SUCCESS', False), ('CANCELLATION_REQUEST_COMPLETE', False)])
def test_cancellation_create_time_cannot_become_completion_time(status, known):
    value = body('tiktok', order_id='order', cancel_id='cancel', cancel_status=status,
        cancellations_role='BUYER', create_time=1790000001)
    value['type'] = 11
    row = parse('tiktok', value)[0]
    assert (row['event_at'] is not None) is known
    if known:
        assert row['event_at'].timestamp() == 1790000001


def test_unknown_time_is_explicit_in_order_log():
    row = SimpleNamespace(platform='shopee', event_type='shopee.tracking_number', event_id='event',
        order_status='TRACKING_NUMBER_UPDATED', event_at=None, received_at='received')
    result = present_operational_event(row)
    assert result['event_at'] is None
    assert '不作为发生时间' in result['time_note']


@pytest.mark.django_db
def test_missing_time_signed_logistics_is_visible_but_unsigned_is_not(setup_order):
    from tests.test_aftersales_event_api import api, make_event
    order, actor, _ = setup_order
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type='tiktok')
    for key, signature in [('signed', 'valid'), ('unsigned', 'not_configured')]:
        make_event(order, key, source_kind='webhook', signature_status=signature,
            event_type='tiktok.cancellation_status', event_at=None,
            order_status='CANCELLATION_REQUEST_COMPLETE', external_return_id='').save()
    events = api(order, actor)['events']
    row = next(r for r in events if r['id'] == 'signed')
    assert row['event_at'] is None and row['time_note']
    assert not any(r['id'] == 'unsigned' for r in events)
