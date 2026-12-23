from datetime import timedelta
import pytest
from django.utils import timezone
from apps.sales_management import aftersales as a, aftersales_api as api
from tests.test_aftersales_actions import example
from tests.test_order_aftersales import case_data, receipt

pytestmark = pytest.mark.django_db


def test_records():
    now = timezone.now().replace(microsecond=0)
    row = {'event': 'SELLER_AGREE_RETURN', 'create_time': int(now.timestamp())}
    parse = a.tiktok_approval
    start = now - timedelta(days=1)
    assert parse({'records': [row]}, start) == now
    assert parse({'records': [dict(row, event='SELLER_AGGREE_RETURN')]}, start) == now
    for data in [{'records': [row], 'next_page_token': 'more'}, {'records': [row, dict(row, create_time=row['create_time']-1)]},
                 {'records': [dict(row, event='ORDER_RETURN')]}, {'records': [dict(row, create_time=1)]}]:
        assert parse(data, start) is None


def test_restore(example):
    user, order, refund, warehouse = example
    refund.requires_physical_return = True
    refund.case_type = 'return_refund'
    refund.requested_at_utc = timezone.now() - timedelta(days=20)
    refund.save()
    case = a.track_source(refund, requires_return=True)
    approved = refund.requested_at_utc + timedelta(days=1)
    assert a.restore_return(user, case, approved, 'RET-1')
    case.refresh_from_db()
    assert not case.expectation_reviewed
    assert case.due_at == approved + timedelta(days=14)
    assert not api.case_data(case)['approval_pending']
    assert case.return_status == 'review'
    assert not a.restore_return(user, case, approved, 'RET-1')
    assert not a.restore_return(user, case, approved, 'RET-2')


@pytest.mark.parametrize('provider', ['jifeng_wms', 'best_ecapi', 'hualei_wms', 'estp_wms'])
def test_cross(example, provider):
    from unittest.mock import patch, Mock
    user, order, refund, wh = example
    refund.requires_physical_return = True
    refund.case_type = 'return_refund'
    refund.save()
    case = a.track_source(refund)
    case.warehouse = type(wh).objects.create(tenant=user.tenant, name='Outbound', code='OUT', country_code='PH')
    case.tracking_no = 'REV'
    case.expected_skus = {'SKU': 1}
    case.save()
    doc = a.WarehouseReturnReceipt.objects.create(warehouse=wh, tenant=user.tenant,
        tracking_no='REV', platform_order_no=order.external_order_id, received_at=timezone.now(), return_no='A')
    doc.lines.create(sku='SKU', received_quantity=1)
    auth = Mock(provider=provider, warehouse_id=wh.pk)
    with patch.object(api, 'return_authorizations', return_value={1: auth}):
        assert api.receipt_candidate(user, case)['number'] == 'A'
        assert not case.allocations.exists()
        doc.tracking_no = 'OTHER'
        doc.save()
        assert api.receipt_candidate(user, case) is None
        case.tracking_no = ''
        case.save()
        assert api.receipt_candidate(user, case)['tracking_verified'] is False
        doc.lines.update(sku='OTHER')
        assert api.receipt_candidate(user, case) is None


@pytest.mark.parametrize('platform', ['shopee', 'tiktok', 'lazada'])
def test_read_scope(example, platform):
    from unittest.mock import Mock, patch
    from apps.sales_management.management.commands import restore_return_evidence as mod
    user, order, refund, wh = example
    refund.external_return_id = '123456789'
    refund.platform.code = platform
    grant = Mock(platform=platform, tenant_id=user.tenant_id, store_id=order.store_id, status='active',
                 revoked_at=None, platform_store_id='fixture', shop_cipher='fixture', integration_config=Mock(tenant_id=user.tenant_id))
    case = Mock(refund=refund, tracking_no='', store_id=order.store_id, tenant_id=user.tenant_id, order_id=order.pk)
    client = Mock()
    timestamp = timezone.now().replace(microsecond=0)
    refund.requested_at_utc = timestamp - timedelta(days=2)
    client._request.return_value = {'code':0, 'data':{'records':[
        {'event':'SELLER_AGGREE_RETURN','create_time':int(timestamp.timestamp())}]}}
    facts = {'return_sn':refund.external_return_id, 'status':'ok', 'buyer_return':{'tracking_number':'RET'}}
    with patch.object(type(refund), 'source_run', Mock(sync_job=Mock(store_authorization=grant))), patch.multiple(
            mod, TikTokReadonlyClient=Mock(return_value=client), ShopeeReadonlyClient=Mock(return_value=client),
            LazadaReadonlyClient=Mock(return_value=client), collect_return_logistics=Mock(return_value=(facts, [])),
            lazada_return_logistics=Mock(return_value=(facts, {}))):
        assert mod.fetch(case) == ((timestamp, '') if platform == 'tiktok' else (None, 'RET'))
        if platform == 'lazada':
            refund.sales_order = None
            case.order_id = None
            assert mod.fetch(case) == (None, '')
        grant.store_id += 1
        with pytest.raises(ValueError):
            mod.fetch(case)
        assert client.preflight.call_count == (2 if platform == 'lazada' else 1)


def test_signed_approval(example):
    from apps.integrations.models import WebhookEvent
    from apps.sales_management.management.commands.restore_return_evidence import signed_approval
    user, order, refund, wh = example
    now = timezone.now()
    refund.requested_at_utc = now - timedelta(days=1)
    fields = dict(tenant=user.tenant, platform='shopee', external_shop_id='A',
        external_order_id=order.external_order_id, external_return_id=refund.external_return_id,
        event_type='shopee.return_status', source_kind='webhook', order_status='PROCESSING',
        signature_status='valid', processing_status='processed', event_at=now, payload_hash='a'*64)
    for i, override in enumerate([dict(external_shop_id='B'), dict(signature_status='invalid'),
            dict(external_return_id='other'), dict(event_at=now - timedelta(days=3)),
            dict(order_status='REQUESTED')]):
        WebhookEvent.objects.create(**(fields | override), event_id=str(i))
    assert signed_approval(refund, 'shopee', 'A') is None
    WebhookEvent.objects.create(**fields, event_id='good')
    assert signed_approval(refund, 'shopee', 'A') == now
    WebhookEvent.objects.create(**(fields | dict(event_at=now-timedelta(hours=1))), event_id='second')
    assert signed_approval(refund, 'shopee', 'A') is None


def test_lazada_signed_return_history(example):
    from apps.integrations.models import WebhookEvent
    from unittest.mock import Mock
    user, order, refund, wh = example
    now = timezone.now()
    auth = Mock(platform='lazada', tenant_id=user.tenant_id, store_id=order.store_id, region='PH',
                platform_store_id='123', status='active', revoked_at=None)
    fields = dict(tenant=user.tenant, platform='lazada', external_shop_id='lazada_ph:123',
        external_order_id=order.external_order_id, external_return_id=refund.external_return_id,
        event_type='lazada.return_status', source_kind='webhook', order_status='RTM_SHIPPING_BACK',
        signature_status='valid', processing_status='processed', event_at=now, payload_hash='a'*64)
    for i, override in enumerate([dict(external_shop_id='lazada_my:123'), dict(signature_status='invalid'),
                                 dict(external_return_id='other'), dict(order_status='REFUND_PENDING'), {}]):
        WebhookEvent.objects.create(**(fields | override), event_id=str(i))
    assert api.lazada_return_history(refund, auth) == [{'status':'RTM_SHIPPING_BACK','at':now}]
    auth.store_id += 1
    assert api.lazada_return_history(refund, auth) == []
    assert not a.AftersalesCase.objects.filter(refund=refund, platform_approved_at__isnull=False).exists()


def test_reviewed_cross_warehouse_needs_reverse_identifier(case_data):
    from unittest.mock import patch
    user, wh, order, case = case_data
    case.warehouse = wh
    case.expectation_reviewed = True
    case.save()
    other = type(wh).objects.create(tenant=user.tenant, name='Other', code='SENT', country_code='PH')
    with patch.object(a, 'outbound_warehouse', return_value=other):
        a.ingest_receipt(user, wh, receipt(order, wh))
    assert not case.allocations.exists()
