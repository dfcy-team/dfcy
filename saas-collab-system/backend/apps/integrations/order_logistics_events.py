"""Bounded official order/logistics messages; delivery time is not event time."""
import hashlib
import json
from datetime import datetime, timezone


UNKNOWN_TIME_TYPES = ('shopee.tracking_number', 'tiktok.cancellation_status')


_STATUS_TITLES = {
    ('lazada', 'lazada.fulfillment_status', 'CANCELLED'): '物流履约已取消',
    ('lazada', 'lazada.fulfillment_status', 'DELIVERED'): '包裹已送达',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_1ST_ATTEMPT_FAILED'): '首次派送失败',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_DELIVERY_FAILED'): '包裹派送失败',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_IB_SUCCESS_FIRST_MILE_HUB'): '包裹已进入首程枢纽',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OB_SUCCESS_FIRST_MILE_HUB'): '包裹已离开首程枢纽',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_IB_SUCCESS_IN_SORT_CENTER'): '包裹已进入分拣中心',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OB_SUCCESS_IN_SORT_CENTER'): '包裹已离开分拣中心',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OUT_FOR_DELIVERY'): '包裹派送中',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PACKAGE_STATIONED_IN'): '包裹已入站',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PACKAGE_STATIONED_OUT'): '包裹已出站',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PICKUP_SIGN_IN_FAILURE'): '包裹揽收失败',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PICKUP_SIGN_IN_SUCCESS'): '包裹已揽收',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_REATTEMPTS_FAILED'): '多次派送失败',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_REDELIVERY'): '包裹再次派送中',
    ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_RETURN_AT_TRANSIT_HUB'): '退回包裹已到中转枢纽',
    ('lazada', 'lazada.fulfillment_status', 'READY_TO_SHIP'): '待安排发货',
    ('lazada', 'lazada.fulfillment_status', 'READY_TO_SHIP_PENDING'): '发货准备待处理',
    ('lazada', 'lazada.fulfillment_status', 'TRANSIT_TO_SHIP'): '包裹交运流转中',
    ('lazada', 'lazada.order_line_status', 'unpaid'): '订单商品待付款',
    ('lazada', 'lazada.order_line_status', 'pending'): '订单商品待处理',
    ('lazada', 'lazada.order_line_status', 'packed'): '订单商品已打包',
    ('lazada', 'lazada.order_line_status', 'ready_to_ship'): '订单商品待发货',
    ('lazada', 'lazada.order_line_status', 'shipped'): '订单商品已发货',
    ('lazada', 'lazada.order_line_status', 'delivered'): '订单商品已送达',
    ('lazada', 'lazada.order_line_status', 'canceled'): '订单商品已取消',
    ('lazada', 'lazada.order_line_status', 'shipped_back'): '订单商品已寄回',
}

def _text(value, limit=191):
    if type(value) is int and value > 0:
        value = str(value)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError('Invalid identifier')
    return value


def _time(value):
    if type(value) is not int or not 0 < value < 253402300800:
        raise ValueError('Invalid event time')
    return datetime.fromtimestamp(value, timezone.utc)


def parse_extra_events(platform, body):
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError('Invalid notification')
    number = payload.get('code' if platform == 'shopee' else 'type' if platform == 'tiktok' else 'message_type')
    if (platform, number) not in {('shopee', 4), ('tiktok', 4), ('tiktok', 11), ('lazada', 14)}:
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        raise ValueError('Invalid event data')
    shop = _text(payload.get('seller_id' if platform == 'lazada' else 'shop_id'))
    sent = _time(payload.get('timestamp'))
    rows = []

    def add(order, kind, status, at, identity, **extra):
        order, status = _text(order), _text(status, 80)
        rows.append(dict(shop_id=shop, order_sn=order, kind=kind, status=status,
            event_at=at, sent_at=sent, body_hash=hashlib.sha256(body).hexdigest(),
            event_key=hashlib.sha256(json.dumps([platform, shop, order, kind, status, identity],
                separators=(',', ':')).encode()).hexdigest(), **extra))

    if platform == 'shopee':
        package, tracking = _text(data.get('package_number') or data.get('forder_id')), _text(data.get('tracking_no'))
        # Code 4 provides a request timestamp only, no business change timestamp.
        add(data.get('ordersn'), 'tracking_number', 'TRACKING_NUMBER_UPDATED', None,
            [package, tracking], package_id=package, tracking_number=tracking)
    elif platform == 'lazada':
        site = _text(payload.get('site'), 20)
        if site not in {'lazada_ph', 'lazada_my', 'lazada_th', 'lazada_vn', 'lazada_sg', 'lazada_id'}:
            raise ValueError('Invalid site')
        package, at = _text(data.get('fulfillment_package_id')), _time(data.get('status_update_time'))
        add(data.get('trade_order_id'), 'fulfillment_status', data.get('status'), at,
            [package, at.isoformat()], package_id=package, site=site)
    elif number == 11:
        status, cancel_id = _text(data.get('cancel_status'), 80), _text(data.get('cancel_id'))
        requested = _time(data.get('create_time'))
        # create_time means request creation, never cancellation/refund completion.
        at = requested if status == 'CANCELLATION_REQUEST_PENDING' else None
        add(data.get('order_id'), 'cancellation_status', status, at, cancel_id,
            cancellation_id=cancel_id, role=_text(data.get('cancellations_role'), 20))
    else:
        packages = data.get('package_list')
        if not isinstance(packages, list) or not 1 <= len(packages) <= 32:
            raise ValueError('Invalid package batch')
        at, status = _time(data.get('update_time')), _text(data.get('sc_type'), 80)
        for package in packages:
            if not isinstance(package, dict):
                raise ValueError('Invalid package')
            package_id, orders = _text(package.get('package_id')), package.get('order_id_list')
            if not isinstance(orders, list) or not 1 <= len(orders) <= 32 or len(rows) + len(orders) > 64:
                raise ValueError('Invalid order batch')
            for order in orders:
                add(order, 'package_update', status, at, [package_id, at.isoformat()], package_id=package_id)
    return rows


def present_operational_event(row):
    labels = {'shopee.tracking_number': '平台运单号更新',
        'lazada.fulfillment_status': '物流履约状态：', 'tiktok.package_update': '包裹关系变更：',
        'tiktok.cancellation_status': '取消申请状态：'}
    title = _STATUS_TITLES.get((row.platform, row.event_type, row.order_status))
    label = labels.get(row.event_type)
    if label is None and title is None:
        return None
    result = dict(id=row.event_id, status=row.order_status, event_type=row.event_type,
        event_at=row.event_at, received_at=row.received_at, completed_scenario='',
        source=('平台状态推送' if row.event_type == 'lazada.order_line_status' else
                '平台取消推送' if row.event_type == 'tiktok.cancellation_status' else '平台物流推送'),
        title=title or (label if row.event_type == 'shopee.tracking_number' else label + row.order_status))
    if row.event_at is None:
        result['time_note'] = '平台未提供准确节点时间；推送接收时间不作为发生时间'
    return result
