from types import SimpleNamespace as NS

import pytest

from apps.sales_management.aftersales_links import image_url, incremental, finance_evidence, attach_credits
from apps.integrations.adapters import MarketplaceRefundAdapter
from tests.test_order_aftersales import case_data
from tests.test_aftersales_actions import BASE, client_for, example
from tests.test_sales_management import grant

pytestmark = pytest.mark.django_db


def test_image_lookup(case_data):
    from apps.listings.models import PlatformProductDetail
    user, _, order, case = case_data
    line = order.items.first()
    line.platform_product_id = 'p'
    line.platform_variant_id = 'v'
    line.save()
    url = 'https://down-ph.img.susercontent.com/file/example'
    item = PlatformProductDetail.objects.create(tenant=user.tenant, platform=order.platform, store=order.store,
        platform_product_id='p', platform_variant_id='v',platform_image_url=url)
    def product():
        return client_for(user).get(BASE,dict(unified=1)).json()['data']['results'][0]['products'][0]
    assert product()['image']==url
    item.platform_product_id='other'
    item.save()
    assert 'image' not in product()
    assert not image_url('https://img.susercontent.com.example.org/test')


@pytest.mark.parametrize('creator,amount,expected',[('buyer','1.01',True),('seller','1',False),
                                                     ('buyer','NaN',False),('b***','1',False)])
def test_proposal(creator,amount,expected):
    adapter = object.__new__(MarketplaceRefundAdapter)
    adapter.config = NS(platform='shopee')
    adapter.authorization = NS(store=NS(id=1,currency='PHP'))
    record = dict(return_sn='R1',order_sn='O1',return_solution=0,status='PROCESSING',user=dict(username='buyer'),
        create_time=1738800000,update_time=1738800000,refund_amount='2',
        negotiation=dict(negotiation_status='PENDING_RESPOND',latest_offer_creator=creator,
                         latest_solution='RETURN_REFUND',latest_offer_amount=amount,offer_due_date=4000000000))
    result = MarketplaceRefundAdapter.normalize_record.__wrapped__(adapter,record)
    offer = result['return_context']['buyer_offer']
    assert bool(offer) == expected
    if expected:
        assert offer==dict(kind='RETURN_REFUND',amount='1.01',currency='PHP')


def test_scope(example):
    user,order,r,_=example
    assert finance_evidence(user,r) is None
    grant(user,'finance.view')
    user.refresh_from_db()
    assert finance_evidence(type(user).objects.get(pk=user.pk),r)==dict(lines=[],more=False)
    assert incremental(NS(integration_config=NS(platform_config={}),sync_scope={}))
    assert not incremental(NS(integration_config=NS(platform_config={}),sync_scope={'mode':'range'}))
    assert not incremental(NS(integration_config=NS(platform_config={}),sync_scope={'execution_mode':'mock'}))
    assert not client_for(user).get(BASE+'options/').json()['data']['sync_jobs']


def test_credit(case_data):
    from apps.finance.models import WarehouseCostPosting
    user,_,order,case=case_data
    grant(user,'finance.view')
    row={'id':54,'receipt_id':61}
    posting=WarehouseCostPosting.objects.create(order=order,tenant=user.tenant,store=order.store,
        external_order_id=order.external_order_id,business_date='2026-11-02',source_key='x',event='return',
        amount='5.500000',evidence=dict(source_id='warehouse-return-cost:54',currency='CNY',
            source_proof=dict(return_allocation_id=54,return_receipt_id=61)))
    attach_credits(user,case,[row])
    assert row['credit']['amount']=='5.500000'
    row.pop('credit')
    row['receipt_id']=60
    attach_credits(user,case,[row])
    assert 'credit' not in row


def test_job_and_ledger(example):
    from apps.integrations.models import (MarketplaceStoreAuthorization, authorization_service_write,
        marketplace_identity_key, marketplace_store_binding_key)
    from apps.finance.models import PlatformFinanceTransaction
    from apps.sales_management.aftersales_links import sync_options
    from apps.masterdata.models import StoreMaster
    user, order, refund, _=example
    job=refund.source_run.sync_job
    cfg=job.integration_config
    cfg.platform_config={'api_type':'marketplace'}
    cfg.save()
    with authorization_service_write():
        identity = marketplace_identity_key('shopee','PH','10001')
        auth=MarketplaceStoreAuthorization.objects.create(tenant=user.tenant,store=order.store,integration_config=cfg,
            platform='shopee',region='PH',platform_store_id='10001',platform_identity_key=identity,
            active_platform_identity_key=identity,active_store_binding_key=marketplace_store_binding_key(user.tenant_id,'shopee',order.store_id),
            merchant_subject_id='fixture',credential_id='TEST_ONLY',token_id='TEST_ONLY',status='active',created_by=user,updated_by=user)
    job.store_authorization=auth
    job.sync_scope={'execution_mode':'live_readonly','query':{'mode':'incremental'}}
    job.save()
    grant(user,'integrations.run_live_readonly')
    grant(user,'finance.view')
    user=type(user).objects.get(pk=user.pk)
    stores=StoreMaster.objects.filter(pk=order.store_id)
    assert not sync_options(user,stores)
    user.is_superuser=True  # isolated fixture only
    assert sync_options(user,stores)[0]['id']==job.pk
    job.sync_scope['query']['mode']='range'
    job.save()
    assert not sync_options(user,stores)
    for key,currency,kind in [('a','PHP','refund'),('b','THB','refund'),('c','PHP','income')]:
        tx=PlatformFinanceTransaction.objects.create(tenant=user.tenant,platform='shopee',store=order.store,
            authorization=auth,source_run=refund.source_run,source_key=key,external_transaction_id=key,
            sales_order=order,external_order_id=order.external_order_id,raw_fee_name='refund',
            raw_amount=10,signed_amount=-10,fee_category=kind,currency=currency,
            occurred_at_utc=refund.requested_at_utc,business_date='2026-10-01',match_status='matched')
        from apps.finance import models as fm
        if hasattr(fm,'ShopeeSettlementPosting'):
            fm.ShopeeSettlementPosting.objects.create(settlement=tx,store_id=order.store_id,
                currency=currency,external_order_id=order.external_order_id,business_date=tx.business_date,
                refund='-3.50' if kind=='refund' else '0')
    if hasattr(fm,'ShopeeSettlementPosting'):
        from decimal import Decimal
        assert Decimal(finance_evidence(user,refund)['lines'][0]['signed_amount'])==Decimal('-3.50')
        for platform in ('tiktok','lazada'):
            order.platform.platform_type=platform
            refund.platform=order.platform
            tx.platform=platform
            tx.save()
            if platform=='tiktok':
                fm.TikTokFinancePosting.objects.create(source=tx,order_reference=order.external_order_id,
                    pending_reason='',amounts={'refund':'-1.40'})
            else:
                original=PlatformFinanceTransaction.objects.get(source_key='a')
                fm.LazadaFinancePosting.objects.create(source=tx,kind='refund',amount='-1.40',original_settlement=original)
            assert Decimal(finance_evidence(user,refund)['lines'][0]['signed_amount'])==Decimal('-1.40')
        order.platform.platform_type='shopee'
    assert [r['external_transaction_id'] for r in finance_evidence(user,refund)['lines']]==['a']


def test_persisted_offer_and_stale_guard(example):
    from apps.sales_management.services import upsert_normalized_refund
    user, order, refund, _=example
    offer=dict(kind='REFUND',amount='2.50',currency='PHP')
    payload=dict(store_id=order.store_id,external_order_id=order.external_order_id,external_return_id='R2',
        requested_at_utc=refund.requested_at_utc.isoformat(), updated_at_utc=refund.updated_at_utc.isoformat(),
        currency='PHP',case_type='refund_only',raw_status='PROCESSING',normalized_status='processing',
        refund_amount='9.00',items=[],return_context=dict(buyer_offer=offer,offer_deadline='2026-12-01T00:00:00+00:00'))
    r=upsert_normalized_refund(tenant=user.tenant,payload=payload,source_run=refund.source_run)
    def get():
        return client_for(user).get(BASE+'cases/refund:'+str(r.pk)+'/').json()['data']
    assert get()['buyer_offer']==offer
    from datetime import timedelta
    r.updated_at_utc += timedelta(seconds=5)
    r.save()
    assert 'buyer_offer' not in get()


@pytest.mark.parametrize('platform,domain', [('tiktok','p16-oec-sg.ibyteimg.com'),('lazada','ph-live.slatic.net')])
def test_linked_line_images(example,platform,domain):
    from apps.listings.models import PlatformProductDetail
    from apps.sales_management.aftersales_links import attach_images
    _,order,refund,_=example
    url='https://'+domain+'/test'
    PlatformProductDetail.objects.create(tenant=order.tenant,platform=order.platform,store=order.store,
        platform_product_id='prod',platform_variant_id='var',platform_image_url=url)
    linked=NS(sales_order_id=order.pk,external_line_id='line',platform_product_id='prod',platform_variant_id='var',seller_sku='x')
    line=NS(platform_product_id='' if platform=='tiktok' else 'prod',platform_variant_id='var' if platform=='tiktok' else 'alt',
        seller_sku='x',external_order_item_id='line',sales_order_item=linked)
    refund.display_items=[line]
    row=dict(source_key='r',source_type='refund_return',platform=platform,products=[{}])
    attach_images(order.tenant_id,{'r':refund},[row])
    assert row['products'][0]['image']==url
    row['products']=[{}]
    linked.sales_order_id=0
    attach_images(order.tenant_id,{'r':refund},[row])
    assert not row['products'][0]
    assert image_url('https://cf.shopee.ph/file/test')
