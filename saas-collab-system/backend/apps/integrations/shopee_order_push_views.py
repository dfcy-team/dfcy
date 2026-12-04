"""Direct signed Shopee order and aftersales notifications."""
import json
import logging
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .custody import CustodyError, get_custody_backend
from .models import MarketplaceStoreAuthorization, PlatformIntegrationConfig, WebhookEvent, marketplace_authorization_api_type
from .raw_services import archive_webhook_payload
from .shopee_order_events import parse_status_event, verify_signature
from .aftersales_events import parse_shopee_returns
from .order_logistics_events import parse_extra_events


_rejection_shapes = set()


def _log_rejection_shape(request):
    # Bounded bootstrap diagnostics: never log payload values, signatures or secrets.
    if len(request.body) > 2048 or len(_rejection_shapes) >= 4:
        return
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeError):
        value = {}
    keys = tuple(k for k in ('code', 'shop_id', 'timestamp', 'data', 'challenge', 'is_test') if isinstance(value, dict) and k in value)
    code = value.get('code') if isinstance(value, dict) and type(value.get('code')) is int else None
    shape = (bool(request.headers.get('Authorization')), len(request.body), code, keys)
    if shape not in _rejection_shapes:
        _rejection_shapes.add(shape)
        logging.getLogger(__name__).warning('shopee_callback_rejected_shape auth=%s bytes=%s code=%s keys=%s', *shape)


def _is_verification_probe(body, options):
    started = options.get('callback_verification_started_at')
    if (options.get('order_push_enabled') is not False or type(started) is not int
            or not started <= timezone.now().timestamp() <= started + 300
            or len(body) > 2048):
        return False
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        return False
    # Setup acknowledgements never represent or persist subscribed business events.
    return isinstance(payload, dict) and bool(payload) and payload.get('code') not in (3, 4, 29)


def _active_account(config, shop_id):
    account = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=config.tenant_id, integration_config=config, platform='shopee',
        platform_store_id=shop_id, status='active',
    ).first()
    if account and (not account.expires_at or account.expires_at > timezone.now()):
        return account
    return None


@csrf_exempt
@require_POST
def receive(request, config_id):
    if len(request.body) > 65536:
        return HttpResponse(status=413)
    config = PlatformIntegrationConfig.objects.filter(
        pk=config_id, platform='shopee', status__in=('active', 'verified'),
    ).first()
    options = (config.platform_config or {}) if config else {}
    callback_url = options.get('order_push_callback_url', '')
    if not config or marketplace_authorization_api_type(config) != 'marketplace' or not (options.get('order_push_enabled') is True or options.get('aftersales_push_enabled') is True) or not callback_url:
        return HttpResponse(status=404)
    try:
        reference = options.get('push_secret_reference') or config.credential_id or options.get('app_secret_reference')
        key = get_custody_backend().retrieve_secret(reference)
    except CustodyError:
        return HttpResponse(status=503)
    if not verify_signature(callback_url, request.body, key, request.headers.get('Authorization', '')):
        _log_rejection_shape(request)
        return HttpResponse(status=401)
    if _is_verification_probe(request.body, options):
        return HttpResponse(status=204)
    try:
        is_return = json.loads(request.body).get('code') == 29
        entries = parse_shopee_returns(request.body) if is_return else (parse_extra_events('shopee', request.body) or [parse_status_event(request.body)])
        data = entries[0]
    except (ValueError, TypeError, AttributeError, UnicodeError, OverflowError, OSError):
        _log_rejection_shape(request)
        return HttpResponse(status=400)
    if options.get('aftersales_push_enabled' if is_return else 'order_push_enabled') is not True:
        return HttpResponse(status=404)
    with transaction.atomic():
        locked = PlatformIntegrationConfig.objects.select_for_update().get(pk=config.pk)
        if locked.status not in ('active', 'verified') or locked.platform_config != config.platform_config or locked.credential_id != config.credential_id:
            return HttpResponse(status=409)
        account = _active_account(config, data['shop_id'])
        if account is None:
            return HttpResponse(status=403)
        for data in entries:
            event, created = WebhookEvent.objects.get_or_create(
                tenant_id=config.tenant_id, platform='shopee', event_id=data['event_key'],
                defaults={'event_type': 'shopee.' + data['kind'] if 'kind' in data else 'shopee.order_status:' + data['shop_id'],
                          'external_shop_id': data['shop_id'], 'external_order_id': data['order_sn'],
                          'external_return_id': data.get('return_sn', ''),
                          'order_status': data['status'], 'completed_scenario': data.get('completed_scenario', ''),
                          'event_at': data['event_at'],
                          'signature_status': 'valid', 'payload_hash': data['body_hash'],
                          'processing_status': 'processed', 'processed_at': timezone.now()},
            )
            if created:
                archive_webhook_payload(event, {
                    **data, 'event_at': data['event_at'].isoformat() if data['event_at'] else None, 'sent_at': data['sent_at'].isoformat(),
                    'store_id': account.store_id,
                })
    # Shopee requires a 2xx response with an empty body, after durable persistence.
    return HttpResponse(status=204)


receive.signed_webhook_guard = {
    "owner": "integrations",
    "methods": ["POST"],
    "handler": "apps.integrations.shopee_order_push_views.receive",
    "guard_functions": [verify_signature, parse_status_event, _active_account],
}
receive.declared_http_methods = ("POST",)
