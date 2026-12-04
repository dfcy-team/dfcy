"""Bounded, explicit per-return history lookup; never triggered by viewing an order."""
import hashlib
import json
from datetime import datetime, timezone as dt_timezone
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from .aftersales_events import event_text, event_time
from .models import MarketplaceStoreAuthorization, WebhookEvent, marketplace_authorization_api_type
from .raw_services import archive_aftersales_history
from .readonly_clients import TikTokReadonlyClient, LazadaReadonlyClient
from .net_guard import PlatformHttpClient


def _record(platform, shop, order, return_id, item, *, line='', endpoint=''):
    if platform == 'tiktok':
        at = event_time(item.get('create_time'))
        status, role = event_text(item.get('event'), 80), event_text(item.get('role'), 20)
        if role not in {'BUYER', 'SELLER', 'OPERATOR', 'SYSTEM'}:
            raise ValueError('Unknown return actor')
        kind = 'tiktok.return_history:' + role
    else:
        stamp = item.get('time')
        if type(stamp) is not int or not 0 < stamp < 253402300800000:
            raise ValueError('Missing history operation time')
        at = datetime.fromtimestamp(stamp / 1000, dt_timezone.utc)
        # This API may only supply communication text/operator, not an action code.
        # Never infer a refund milestone from its timestamp or the latest return status.
        status, kind, role = 'HISTORY_RECORD', 'lazada.return_history', ''
    identity = [platform, shop, order, return_id, line, kind, status, at.isoformat()]
    return dict(event_key=hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest(),
        event_type=kind, status=status, event_at=at, return_id=return_id,
        order_id=order, shop_id=shop, line_id=line, role=role, endpoint=endpoint)


def lookup_history(refund, *, max_calls=6):
    if not 1 <= max_calls <= 10:
        raise ValueError('History call budget must be between 1 and 10')
    platform = refund.platform.platform_type
    if platform not in {'tiktok', 'lazada'}:
        return {'events': [], 'calls': 0, 'complete': False, 'reason': 'No verified Shopee operation-history API; use Return Updates push.'}
    accounts = [a for a in MarketplaceStoreAuthorization.objects.filter(
        tenant_id=refund.tenant_id, store_id=refund.store_id, platform=platform,
        status='active').select_related('integration_config')[:8]
        if marketplace_authorization_api_type(a.integration_config) == 'marketplace']
    if len(accounts) != 1:
        raise ValidationError('A unique active marketplace authorization is required.')
    account = accounts[0]
    client = (TikTokReadonlyClient if platform == 'tiktok' else LazadaReadonlyClient)(
        account.integration_config, authorization=account, http_client=PlatformHttpClient(max_retries=0))
    out = {'events': [], 'calls': 0, 'complete': True, 'unusable_time_records': 0}
    shop = (f'lazada_{account.region.lower()}:' if platform == 'lazada' else '') + account.platform_store_id
    order = refund.sales_order.external_order_id if refund.sales_order_id else ''
    if not order:
        raise ValidationError('Return must be linked to its actual sales order.')
    def read(path, query):
        if out['calls'] >= max_calls:
            raise ValueError('History call budget exhausted')
        out['calls'] += 1
        return client._request(path, query=query) if platform == 'tiktok' else client._request(path, query)
    if platform == 'tiktok':
        path = '/return_refund/202309/returns/' + event_text(refund.external_return_id) + '/records'
        rows = (read(path, {'shop_cipher': account.shop_cipher}).get('data') or {}).get('records')
        if not isinstance(rows, list) or len(rows) > 200:
            raise ValidationError('Invalid or oversized return history.')
        for item in rows:
            try:
                out['events'].append(_record(platform, shop, order, refund.external_return_id, item, endpoint=path))
            except (ValueError, TypeError, AttributeError, OverflowError, OSError):
                out['unusable_time_records'] += 1
    else:
        path = '/rest/order/reverse/return/detail/list'
        data = read(path, {'reverse_order_id': refund.external_return_id}).get('data') or {}
        if str(data.get('reverse_order_id')) != refund.external_return_id or str(data.get('trade_order_id')) != order:
            raise ValidationError('Reverse order response identity mismatch.')
        lines = data.get('reverseOrderLineDTOList')
        if not isinstance(lines, list) or len(lines) > 200:
            raise ValidationError('Invalid return lines.')
        for line in lines:
            line_id = event_text(line.get('reverse_order_line_id'))
            page = 1
            while True:
                if out['calls'] >= max_calls:
                    out['complete'] = False
                    return out
                path = '/rest/order/reverse/return/history/list'
                data = read(path, {'reverse_order_line_id': line_id, 'page_size': 20, 'page_number': page}).get('data') or {}
                rows = data.get('list')
                if not isinstance(rows, list) or len(rows) > 20:
                    raise ValidationError('Invalid history page.')
                for item in rows:
                    try:
                        out['events'].append(_record(platform, shop, order, refund.external_return_id,
                            item, line=line_id, endpoint=path))
                    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
                        out['unusable_time_records'] += 1
                total = (data.get('page_info') or {}).get('total')
                if total is not None:
                    if page * 20 >= int(total):
                        break
                elif len(rows) < 20:
                    break
                page += 1
    return out


def save_history(refund, result):
    """Store API evidence separately from signed pushes, without changing order/refund facts."""
    from apps.commerce.models import RefundReturn
    platform = refund.platform.platform_type
    count = 0
    with transaction.atomic():
        current = RefundReturn.objects.select_for_update().get(pk=refund.pk, tenant_id=refund.tenant_id)
        if (current.store_id, current.platform_id, current.sales_order_id, current.external_return_id) != (
                refund.store_id, refund.platform_id, refund.sales_order_id, refund.external_return_id):
            raise ValidationError('Return identity changed during history lookup.')
        for item in result['events']:
            if item['return_id'] != refund.external_return_id or item['order_id'] != refund.sales_order.external_order_id:
                raise ValidationError('History identity mismatch.')
            safe = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in item.items()}
            digest = hashlib.sha256(json.dumps(safe, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            event, created = WebhookEvent.objects.get_or_create(
                tenant_id=refund.tenant_id, platform=platform, event_id=item['event_key'], defaults={
                    'event_type': item['event_type'], 'external_shop_id': item['shop_id'],
                    'external_order_id': item['order_id'], 'external_return_id': item['return_id'],
                    'order_status': item['status'], 'event_at': item['event_at'],
                    'source_kind': 'readonly_api', 'signature_status': 'not_configured',
                    'processing_status': 'processed', 'processed_at': timezone.now(), 'payload_hash': digest})
            if created:
                archive_aftersales_history(event, safe, item['endpoint'])
                count += 1
    return count
