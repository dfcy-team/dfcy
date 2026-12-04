"""Read-only order presentation, without inferring missing business facts."""
import hashlib
from collections import defaultdict
from datetime import datetime
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware


def attach_event_milestones(tenant_id, rows):
    from django.db.models import Max, Min, Q
    from apps.integrations.models import MarketplaceStoreAuthorization, WebhookEvent
    from .order_event_scope import shop_identity, milestone_filters
    if not rows:
        return
    shops = defaultdict(list)
    for store_id, platform, region, shop_id in MarketplaceStoreAuthorization.objects.filter(
        tenant_id=tenant_id, store_id__in={row['store']['id'] for row in rows}
    ).values_list('store_id', 'platform', 'region', 'platform_store_id'):
        shops[(store_id, platform)].append(shop_identity(platform, region, shop_id))

    by_identity = {}
    order_ids_by_shop = defaultdict(set)
    for row in rows:
        platform = row['platform']
        order_id = row['external_order_id']
        for shop_id in shops[(row['store']['id'], platform)]:
            by_identity[(platform, shop_id, order_id)] = row
            order_ids_by_shop[(platform, shop_id)].add(order_id)
    if not by_identity:
        return
    event_scope = Q()
    for (platform, shop_id), order_ids in order_ids_by_shop.items():
        event_scope |= Q(platform=platform, external_shop_id=shop_id, external_order_id__in=order_ids)
    for event in WebhookEvent.objects.filter(
        event_scope, tenant_id=tenant_id, signature_status='valid'
    ).values(
                'platform', 'external_shop_id', 'external_order_id').annotate(**{
                    key + '_utc': (Max if key == 'cancel_requested_at' else Min)('event_at', filter=value)
                    for key, value in milestone_filters().items()}):
        row = by_identity.get((event['platform'], event['external_shop_id'], event['external_order_id']))
        if row is not None:
            for field in ('completed_at_utc', 'cancelled_at_utc', 'cancel_requested_at_utc'):
                if not row.get(field) and event[field]:
                    row[field] = event[field].isoformat()
                    row.setdefault('time_sources', {})[field] = 'verified_platform_push'


def factual_events(order, warehouse=None, *, known_requested=(), known_confirmed=()):
    events = {}

    def add(value, title, source, status='', *, time_note=''):
        try:
            at = value if isinstance(value, datetime) else parse_datetime(value) if value else None
        except (TypeError, ValueError):
            return
        if at is not None and not is_aware(at):
            at = None
        if at is None and not time_note:
            return
        identity = hashlib.sha256(f'{at.isoformat() if at else "not-provided"}|{title}|{source}|{status}'.encode()).hexdigest()
        events[identity] = dict(id=identity, event_at=at, title=title, source=source, status=status)
        if at is None:
            events[identity]['time_note'] = time_note

    add(order.created_at_utc, '订单创建', '平台订单')
    for field, title in [('paid_at_utc', '买家支付'), ('completed_at_utc', '订单完成'),
                         ('cancelled_at_utc', '订单取消')]:
        add(getattr(order, field, None), title, '平台订单')
    details = order.source_details or {}
    add(details.get('platform_pickup_at_utc'), '平台揽收', '平台订单')
    add(details.get('platform_shipped_at_utc'), '平台安排发货', '平台订单')
    add(details.get('platform_delivered_at_utc'), '平台妥投', '平台订单')
    snapshot = details.get('platform_logistics') or {}
    for package in snapshot.get('packages', []) if isinstance(snapshot, dict) else []:
        for event in package.get('events') or []:
            add(event.get('occurred_at_utc'), event.get('description') or '物流节点更新',
                '平台物流', event.get('status') or '')
    if warehouse and not warehouse.get('stale'):
        for package in warehouse.get('snapshot', {}).get('packages', []):
            identity = package.get('package_no') or package.get('warehouse_order_no') or ''
            add(package.get('shipped_at_utc'), '仓库发货', '仓库接口', identity)
            add(package.get('pickup_at_utc'), '仓库揽收', '仓库接口', identity)
    from django.db.models import BooleanField, Case, Q, Value, When
    from apps.commerce.models import RefundReturn
    from .order_status import PROVIDER_COMPLETED_REFUNDS
    refunds = RefundReturn.objects.filter(
        sales_order_id=order.pk, tenant_id=order.tenant_id,
        store_id=order.store_id, platform_id=order.platform_id,
    ).annotate(_confirmed=Case(
        When(Q(normalized_status='completed') | PROVIDER_COMPLETED_REFUNDS, then=Value(True)),
        default=Value(False), output_field=BooleanField(),
    )).values('external_return_id', 'raw_status', 'requested_at_utc', 'completed_at_utc', '_confirmed')
    for refund in refunds.iterator(chunk_size=100):
        source = '平台售后 · ' + refund['external_return_id']
        if refund['external_return_id'] not in known_requested:
            add(refund['requested_at_utc'], '退款申请', source, time_note='准确申请时间未提供')
        if refund['_confirmed'] and refund['external_return_id'] not in known_confirmed:
            add(refund['completed_at_utc'], '平台确认退款', source, refund['raw_status'],
                time_note='准确退款完成时间未提供')
    return list(events.values())
