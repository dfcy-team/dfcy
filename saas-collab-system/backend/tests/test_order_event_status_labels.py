from datetime import datetime, timezone
from types import SimpleNamespace
import pytest

from apps.integrations import aftersales_events as aftersales
from apps.integrations import order_logistics_events as operational


def row(platform,kind,status,at=None):
    is_return=kind in {'shopee.logistics_status','shopee.return_solution','shopee.return_status',
        'tiktok.return_status','lazada.return_status','lazada.reverse_order_line'}
    return SimpleNamespace(platform=platform,event_type=kind,order_status=status,
        external_return_id='return-1' if is_return else '',source_kind='webhook',
        event_id='event-1',event_at=at,received_at=datetime(2026,12,4,tzinfo=timezone.utc),
        completed_scenario='')


observed=[('lazada', 'lazada.fulfillment_status', 'CANCELLED'), ('lazada', 'lazada.fulfillment_status', 'DELIVERED'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_1ST_ATTEMPT_FAILED'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_DELIVERY_FAILED'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_IB_SUCCESS_FIRST_MILE_HUB'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_IB_SUCCESS_IN_SORT_CENTER'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OB_SUCCESS_FIRST_MILE_HUB'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OB_SUCCESS_IN_SORT_CENTER'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_OUT_FOR_DELIVERY'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PACKAGE_STATIONED_IN'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PACKAGE_STATIONED_OUT'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PICKUP_SIGN_IN_FAILURE'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_PICKUP_SIGN_IN_SUCCESS'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_REATTEMPTS_FAILED'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_REDELIVERY'), ('lazada', 'lazada.fulfillment_status', 'INFO_ST_DOMESTIC_RETURN_AT_TRANSIT_HUB'), ('lazada', 'lazada.fulfillment_status', 'READY_TO_SHIP'), ('lazada', 'lazada.fulfillment_status', 'READY_TO_SHIP_PENDING'), ('lazada', 'lazada.fulfillment_status', 'TRANSIT_TO_SHIP'), ('lazada', 'lazada.return_status', 'CANCEL_INIT'), ('lazada', 'lazada.return_status', 'CANCEL_SUCCESS'), ('lazada', 'lazada.return_status', 'RTM_CANCELED'), ('lazada', 'lazada.reverse_order_line', 'delivered'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_DELIVERY_DONE'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_PENDING_ARRANGE'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_PICKUP_DONE'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_PICKUP_RETRY'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_READY'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_REQUEST_CANCELED'), ('shopee', 'shopee.logistics_status', 'LOGISTICS_REQUEST_CREATED'), ('shopee', 'shopee.return_solution', 'REFUND'), ('shopee', 'shopee.return_status', 'CANCELLED'), ('shopee', 'shopee.return_status', 'JUDGING'), ('tiktok', 'tiktok.return_status', 'RETURN_OR_REFUND_REQUEST_CANCEL')]


@pytest.mark.parametrize('platform,kind,status',observed)
def test_real_observed_english_titles_are_readable_and_preserve_event_facts(platform,kind,status):
    fact=row(platform,kind,status,datetime(2026,12,3,1,2,3,tzinfo=timezone.utc))
    shown=aftersales.present_aftersales_event(fact) or operational.present_operational_event(fact)
    assert shown and status not in shown['title']
    assert any('\u4e00'<=c<='\u9fff' for c in shown['title'])
    assert shown['status']==status and shown['event_type']==kind
    assert shown['event_at']==fact.event_at and shown['received_at']==fact.received_at
    if 'logistics' in kind or 'fulfillment' in kind:
        assert '退款成功' not in shown['title'] and '订单完成' not in shown['title']


@pytest.mark.parametrize('status',['unpaid','pending','packed','ready_to_ship','shipped','delivered','canceled','shipped_back'])
def test_lazada_order_line_has_a_chinese_title_without_changing_source_scope(status):
    shown=operational.present_operational_event(row('lazada','lazada.order_line_status',status))
    assert shown['title'].startswith('订单商品') and status not in shown['title']
    assert shown['source']=='平台状态推送' and shown['event_at'] is None


def test_previously_fixed_buyer_shipping_and_refund_milestones_stay_distinct():
    shown=aftersales.present_aftersales_event(row('tiktok','tiktok.return_status','BUYER_SHIPPED_ITEM'))
    assert shown['title']=='买家已寄回商品' and shown['event_at'] is None
    shown=aftersales.present_aftersales_event(row('lazada','lazada.return_status','CANCEL_SUCCESS'))
    assert shown['title']=='取消申请已通过' and aftersales.event_stage('lazada','CANCEL_SUCCESS','lazada.return_status') is None
    assert aftersales.present_aftersales_event(row('lazada','lazada.return_status','REFUND_SUCCESS'))['title']=='退款成功（商品行）'


def test_unknown_and_wrong_platform_codes_are_not_given_unverified_meanings():
    unknown=aftersales.present_aftersales_event(row('shopee','shopee.logistics_status','FUTURE_CODE'))
    assert unknown['title']=='退货物流状态：FUTURE_CODE'
    wrong=operational.present_operational_event(row('tiktok','lazada.fulfillment_status','DELIVERED'))
    assert wrong['title']=='物流履约状态：DELIVERED'
