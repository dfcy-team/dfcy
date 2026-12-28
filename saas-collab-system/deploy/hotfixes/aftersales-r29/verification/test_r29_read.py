import pytest
from types import SimpleNamespace as NS
from apps.integrations.adapters import MarketplaceRefundAdapter as M
from apps.integrations.sync_services import _freeze_adapter_scope
from apps.sales_management.services import upsert_normalized_refund
from tests.test_aftersales_actions import BASE, client_for, example
from tests.test_shopee_daily_refund_pilot import configured


@pytest.mark.django_db
def test_shopee_summary_without_deadline(example):
    user, order, refund, _ = example
    m = object.__new__(M)
    m.config = NS(platform='shopee')
    m.authorization = NS(store=order.store)
    record = dict(return_sn='R29', order_sn=order.external_order_id, status='PROCESSING',
        return_solution=0, user=dict(username='buyer'), currency='PHP', refund_amount='9',
        create_time=1738800000, update_time=1738800000, tracking_number='TR29',
        reverse_logistics_status='IN_TRANSIT', negotiation=dict(negotiation_status='PENDING_RESPOND',
        latest_offer_creator='buyer', latest_solution='RETURN_REFUND', latest_offer_amount='2.50', offer_due_date=0))
    payload = M.normalize_record.__wrapped__(m, record)
    r = upsert_normalized_refund(tenant=user.tenant,payload=payload,source_run=refund.source_run)
    def get():
        return client_for(user).get(BASE+'cases/refund:'+str(r.pk)+'/').json()['data']
    result = get()
    assert result['buyer_offer']['amount']=='2.50'
    assert not result.get('offer_deadline')
    assert result['reverse_legs']==[dict(number='TR29',status='IN_TRANSIT')]
    from datetime import timedelta
    r.updated_at_utc += timedelta(seconds=1)
    r.save()
    assert not get().get('buyer_offer') and not get().get('reverse_legs')


def test_frozen_logistics():
    assert _freeze_adapter_scope({'include_logistics':True}) == {'include_logistics':True}
    assert not _freeze_adapter_scope({'include_logistics':'invalid'})


def test_daily_reverse(monkeypatch):
    from apps.integrations import shopee_logistics
    from rest_framework.exceptions import ValidationError
    client = configured(monkeypatch)
    sizes, calls = [], []
    def req(path,query,**kwargs):
        if 'page_size' in query:
            sizes.append(query['page_size'])
            return {'response':{'return':[{'return_sn':'R1'}],'more':True}}
        return {'response':{'return_sn':'R1'}}
    def logistics(client,rid):
        calls.append(rid)
        return {'return_sn':rid},[{'endpoint':'reverse'}]
    monkeypatch.setattr(client,'_refund_request',req)
    monkeypatch.setattr(shopee_logistics,'collect_return_logistics',logistics)
    scope=dict(time_from=1,time_to=300,page_size=100,_refund_daily_pilot=True)
    first=client.fetch_returns('',scope)
    assert not calls
    scope['include_logistics']=True
    page=client.fetch_returns('',scope)
    assert page['records'][0]['_platform_logistics']['return_sn']=='R1'
    assert page['raw_responses'][-1]['endpoint']=='reverse'
    client.fetch_returns(page['next_cursor'],scope)
    assert sizes==[20,4,4] and calls==['R1','R1']
    with pytest.raises(ValidationError):
        client.fetch_returns(first['next_cursor'],scope)


@pytest.mark.django_db
@pytest.mark.parametrize('platform,raw,normalized',[
    ('tiktok','AWAITING_BUYER_SHIP','processing'),
    ('lazada','REFUND_PENDING','refund_pending'),
])
def test_detail_and_list_share_platform_status(example, platform, raw, normalized):
    user, order, refund, _ = example
    type(order.platform).objects.filter(pk=order.platform_id).update(platform_type=platform)
    for config in [order.source_run.sync_job.integration_config,refund.source_run.sync_job.integration_config]:
        config.platform=platform
        config.save(update_fields=['platform'])
    type(refund).objects.filter(pk=refund.pk).update(raw_status=raw, normalized_status=normalized,case_type='return_refund')
    client = client_for(user)
    response = client.get(BASE, {'unified':'1','platform':platform,'source_type':'refund_return'}).json()['data']
    row = next(v for v in response['results'] if v['source_key']=='refund:'+str(refund.pk))
    detail = client.get(BASE+'cases/'+row['source_key']+'/').json()['data']
    assert detail['phase_group']==row['phase_group']=='processing'
    assert detail['type_group']==row['type_group']=='return_refund'
    assert detail['platform_record']['raw_status']==raw
    if platform=='tiktok':
        assert detail['reverse_case_status']==row['reverse_case_status']==raw
        assert not detail.get('reverse_legs')

