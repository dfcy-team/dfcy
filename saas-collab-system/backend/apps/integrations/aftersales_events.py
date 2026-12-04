"""Provider aftersales event facts. Delivery and snapshot times are not milestones."""
import hashlib
import json
from datetime import datetime, timezone


_STATUS_TITLES = {
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_PENDING_ARRANGE'): '退货物流待安排',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_READY'): '退货物流已就绪',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_REQUEST_CREATED'): '退货物流请求已创建',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_REQUEST_CANCELED'): '退货物流请求已取消',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_PICKUP_RETRY'): '退货包裹待再次揽收',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_PICKUP_DONE'): '退货包裹已揽收',
    ('shopee', 'shopee.logistics_status', 'LOGISTICS_DELIVERY_DONE'): '退货包裹已送达',
    ('shopee', 'shopee.return_solution', 'REFUND'): '处理方案：仅退款',
    ('shopee', 'shopee.return_status', 'CANCELLED'): '售后申请已取消',
    ('shopee', 'shopee.return_status', 'JUDGING'): '售后申请待平台判定',
    ('tiktok', 'tiktok.return_status', 'RETURN_OR_REFUND_REQUEST_CANCEL'): '退货退款申请已取消',
    ('lazada', 'lazada.return_status', 'CANCEL_INIT'): '取消申请已提交',
    ('lazada', 'lazada.return_status', 'CANCEL_SUCCESS'): '取消申请已通过',
    ('lazada', 'lazada.return_status', 'RTM_CANCELED'): '退货申请已取消',
    ('lazada', 'lazada.reverse_order_line', 'delivered'): '关联订单商品行已送达',
}

def event_text(value, limit=191):
    if type(value) is int and value > 0:
        value = str(value)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError('Invalid event identifier')
    return value


def event_time(value):
    if type(value) is not int or not 0 < value < 253402300800:
        raise ValueError('Invalid event time')
    return datetime.fromtimestamp(value, timezone.utc)


def parse_shopee_returns(body):
    payload = json.loads(body)
    if not isinstance(payload, dict) or payload.get('code') != 29:
        raise ValueError('Expected return updates')
    data = payload.get('data')
    if not isinstance(data, dict) or type(payload.get('shop_id')) is not int or payload['shop_id'] <= 0:
        raise ValueError('Invalid return identity')
    shop = str(payload['shop_id'])
    order, return_id = event_text(data.get('order_sn')), event_text(data.get('return_sn'))
    changes = data.get('updated_values')
    if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
        raise ValueError('Invalid return changes')
    sent = event_time(payload.get('timestamp'))
    digest = hashlib.sha256(body).hexdigest()
    events = []
    for change in changes:
        if not isinstance(change, dict) or change.get('update_field') not in {
            'return_status', 'return_solution', 'seller_proof_status', 'logistics_status',
        }:
            raise ValueError('Unsupported return field')
        field = change['update_field']
        status = event_text(change.get('new_value'), 80)
        old_status = event_text(change['old_value'], 80) if change.get('old_value') not in (None, '') else ''
        at = event_time(change.get('update_time'))
        identity = [shop, order, return_id, field, status, at.isoformat()]
        events.append(dict(shop_id=shop, order_sn=order, return_sn=return_id, status=status,
            old_status=old_status, kind=field, event_at=at, sent_at=sent,
            event_key=hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest(),
            body_hash=digest))
    return events


def event_stage(platform, status, event_type):
    if platform == 'shopee' and event_type == 'shopee.return_status':
        return {'REQUESTED': 'requested', 'PROCESSING': 'approved', 'ACCEPTED': 'confirmed'}.get(status)
    if platform == 'tiktok':
        if event_type.startswith('tiktok.return_history:'):
            role = event_type.split(':', 1)[1]
            if status == 'REFUND_SUCCESS':
                return 'succeeded'
            if status == 'ORDER_REFUND' and role == 'SELLER':
                return 'confirmed'
            if status in {'ORDER_REFUND', 'ORDER_RETURN'} and role == 'BUYER':
                return 'requested'
        if event_type == 'tiktok.return_status':
            return {'RETURN_OR_REFUND_REQUEST_PENDING': 'requested',
                'AWAITING_BUYER_SHIP': 'approved', 'RETURN_OR_REFUND_REQUEST_SUCCESS': 'confirmed',
                'RETURN_OR_REFUND_REQUEST_COMPLETE': 'succeeded'}.get(status)
    if platform == 'lazada' and event_type == 'lazada.return_status':
        return {'REFUND_INIT': 'requested', 'RTM_INIT': 'requested', 'RTW_INIT': 'requested',
            'REFUND_PENDING': 'approved', 'RTW_REFUND_PENDING': 'confirmed',
            'REFUND_SUCCESS': 'succeeded'}.get(status)
    return None


def present_aftersales_event(row):
    """Unknown states remain explicit provider states, never invented refund milestones."""
    if not row.external_return_id:
        return None
    stage = event_stage(row.platform, row.order_status, row.event_type)
    title = {'requested': '退款申请', 'approved': '售后审核通过',
        'confirmed': '平台确认退款', 'succeeded': '退款成功'}.get(stage)
    if row.event_type == 'lazada.return_history':
        title = '售后沟通记录（未提供操作代码）'
    elif row.platform == 'lazada':
        title = (title + '（商品行）') if title else '售后商品行状态：' + row.order_status
    elif (row.platform, row.event_type, row.order_status) == (
            'tiktok', 'tiktok.return_status', 'BUYER_SHIPPED_ITEM'):
        title = '买家已寄回商品'
    elif not title:
        prefix = {'shopee.logistics_status': '退货物流状态',
            'shopee.return_solution': '售后处理方案', 'shopee.seller_proof_status': '售后举证状态'}.get(
                row.event_type, '售后操作' if row.source_kind == 'readonly_api' else '售后状态')
        title = prefix + '：' + row.order_status
    title = _STATUS_TITLES.get((row.platform, row.event_type, row.order_status), title)
    source = '平台售后操作历史（只读接口）' if row.source_kind == 'readonly_api' else '平台售后状态推送'
    return dict(id=row.event_id, title=title, status=row.order_status, event_at=row.event_at,
        received_at=row.received_at, source=source + ' · ' + row.external_return_id,
        return_id=row.external_return_id, event_type=row.event_type,
        time_source='provider_action_record' if row.source_kind == 'readonly_api' else 'provider_status_change',
        event_scope='return_line' if row.platform == 'lazada' else 'return_request')
