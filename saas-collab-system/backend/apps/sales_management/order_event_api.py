from datetime import datetime, timezone
from django.db.models import Min, Max, Q, F
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.integrations.models import MarketplaceStoreAuthorization, WebhookEvent
from .order_presentation import factual_events
from apps.integrations.aftersales_events import event_stage, present_aftersales_event
from .order_event_scope import shop_identity, milestone_filters
from apps.integrations.order_logistics_events import present_operational_event, UNKNOWN_TIME_TYPES


class OrderEventView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = 'sales_management.orders.view'

    def get(self, request, pk):
        from .views import _scoped_orders
        order = get_object_or_404(_scoped_orders(request, self.read_permission_code), pk=pk)
        try:
            page = int(request.query_params.get('page', 1))
            if not 1 <= page <= 10000:
                raise ValueError
        except ValueError:
            raise ValidationError({'page': 'Invalid page.'}) from None
        shops = MarketplaceStoreAuthorization.objects.filter(
            tenant_id=order.tenant_id, store_id=order.store_id,
            platform=order.platform.platform_type).values_list('platform', 'region', 'platform_store_id')
        shops = [shop_identity(*identity) for identity in shops]
        rows = WebhookEvent.objects.filter(
            tenant_id=order.tenant_id, platform=order.platform.platform_type,
            external_shop_id__in=shops,
            external_order_id=order.external_order_id).filter(
                Q(event_at__isnull=False) | Q(event_type__in=UNKNOWN_TIME_TYPES)).filter(
                Q(source_kind='webhook', signature_status='valid') |
                (Q(source_kind='readonly_api', signature_status='not_configured', processing_status='processed') &
                 (Q(event_type__startswith='tiktok.return_history:') | Q(event_type='lazada.return_history'))))
        rows = rows.exclude(event_type='lazada.return_history')
        milestones = rows.aggregate(**{key: (Max if key == 'cancel_requested_at' else Min)(
            'event_at', filter=value) for key, value in milestone_filters().items()})
        from .order_warehouse_summary import attach_warehouse_summaries
        summary = {'id': order.pk}
        attach_warehouse_summaries(request.user, [summary])
        known_requested, known_confirmed = set(), set()
        for return_id, platform, status, kind in rows.exclude(external_return_id='').values_list(
                'external_return_id', 'platform', 'order_status', 'event_type').iterator(chunk_size=100):
            stage = event_stage(platform, status, kind)
            if stage == 'requested':
                known_requested.add(return_id)
            elif stage in {'confirmed', 'succeeded'}:
                known_confirmed.add(return_id)
        facts = factual_events(order, summary['warehouse_summary'],
            known_requested=known_requested, known_confirmed=known_confirmed)
        end = page * 100
        start = end - 100
        offset = max(0, start - len(facts))
        events = [present_aftersales_event(row) or present_operational_event(row) or dict(id=row.event_id, status=row.order_status,
                       completed_scenario=row.completed_scenario, event_at=row.event_at,
                       received_at=row.received_at, source='平台状态推送',
                       title=('售后商品行状态：' if row.event_type == 'lazada.reverse_order_line' else
                              '订单商品行状态：') + row.order_status if row.platform == 'lazada' else
                              ({'CANCEL': '订单取消', 'COMPLETED': '订单完成', 'ON_HOLD': '订单暂缓',
                                'AWAITING_SHIPMENT': '待发货', 'AWAITING_COLLECTION': '待揽收',
                                'IN_TRANSIT': '运输中', 'DELIVERED': '包裹已妥投'}.get(row.order_status, '')
                               if row.platform == 'tiktok' else ''),
                       event_type=row.event_type)
                  for row in rows.order_by(F('event_at').desc(nulls_first=True), '-event_id')[offset:end]]
        events.extend(facts)
        events.sort(key=lambda item: (item['event_at'] is None,
                    item['event_at'] or datetime.min.replace(tzinfo=timezone.utc), item['id']), reverse=True)
        count = rows.count() + len(facts)
        return success_response({'events': events[start-offset:start-offset+100], 'count': count,
            'page': page, 'has_more': count > end, 'limited': False, 'milestones': milestones,
            'message': '根据已保存的平台事实和状态推送整理；缺少准确时间的售后节点单独置前，不使用更新时间推算完成时间；其余记录最新在前，物流妥投不等于订单完成。'})
