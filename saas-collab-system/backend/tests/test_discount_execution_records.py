import uuid

import pytest
from unittest.mock import patch

from tests.test_discounts import shop, authorize
from apps.discounts.services import run_batch
from apps.discounts.records import snapshot
from apps.discounts.models import Attempt, Batch
from apps.masterdata.models import StoreMaster

url = '/api/internal/marketing/discounts/shopee/batches/'


def make_batch(user, store, status):
    batch = Batch.objects.create(tenant=user.tenant, user=user, platform='shopee', source='quick',
                                 status=status, request_id=uuid.uuid4())
    Attempt.objects.create(batch=batch, store=store, target={'rows':[3]}, status=status)
    return batch


def test_summary_counts_visible_batches_once(shop):
    user, store, client = shop
    other = StoreMaster.objects.create(tenant=user.tenant, platform=store.platform, code='A2',
                                       name='Other store', country_code='PH', currency='PHP', timezone='Asia/Manila')
    make_batch(user, other, 'failed')
    running = make_batch(user, store, 'running')
    Attempt.objects.create(batch=running, store=other, status='queued', target={})
    for i in range(21):
        make_batch(user, store, 'succeeded')
    with patch('apps.discounts.views.stores_for', return_value=StoreMaster.objects.filter(pk=store.pk)):
        result = client.get(url, {'stats':1,'status':'in_progress'}).data['data']
        assert result['status_counts'] == {'running':1, 'succeeded':21}
        assert len(result['rows']) == 1
        assert result['rows'][0]['store_code'] == store.code
        assert result['rows'][0]['store_count'] == 1
        assert client.get(url, {'stats':1,'store':'A2'}).data['data']['status_counts']=={}
    data = client.get(url, {'stats':1,'status':'errors'}).data['data']
    assert data['status_counts']['running']==1 and len(data['rows'])==1
    assert 'status_counts' not in client.get(url, {'active':1}).data['data']
    assert client.get(url, {'stats':1,'source':'manage'}).data['data']['status_counts']=={}


def test_detail_counts_independent_of_page_and_filters(shop):
    user, store, client = shop
    batch = make_batch(user,store,'uncertain')
    for status,msg in [('failed','本组前序操作中断，此项未提交'),('failed','请求被拒绝'),('noop','')]:
        Attempt.objects.create(batch=batch,store=store,status=status,message=msg,target={'rows':[7]})
    entry = client.get(url, {'stats':1}).data['data']['rows'][0]
    assert entry['counts']['failed']==2
    assert entry['result_counts']=={'uncertain':1,'not_submitted':1,'failed':1,'noop':1}
    for selected, expected in [('uncertain','uncertain'),('not_submitted','failed'),('errors','failed'),('noop','noop')]:
        data = client.get(f'{url}{batch.pk}/',{'summary':1,'result':selected,'page_size':1}).data['data']
        assert data['result_counts']=={'uncertain':1,'not_submitted':1,'failed':1,'noop':1}
        assert not data['more'] and data['rows'][0]['status']==expected
        if expected=='failed':
            assert ('未提交' in data['rows'][0]['message']) == (selected=='not_submitted')


@pytest.fixture
def completed(shop):
    user, store, client = shop
    batch = make_batch(user, store, 'succeeded')
    return client, batch, None


def test_visible_config_lines_and_readback(completed):
    client, batch, _ = completed
    a = batch.attempts.get()
    rule = dict(store_id=a.store_id, activity_ids=[1], spu='ABC', spec1='', spec2='L')
    snapshot(batch, [rule, {**rule,'spec1':'01'}], [3,7], {1:{'name':'Synthetic'}}, 'synthetic')
    a.target.update(seller_sku='ABC-black-L',activity_id=1,readback_price='10')
    a.save()
    Attempt.objects.create(batch=batch,store_id=a.store_id,target={'rows':[7]},status='skipped')
    records = url
    path=f'{records}{batch.pk}/'
    data=client.get(path,{'summary':1}).data['data']
    assert [r['line'] for r in data['configs']]==[3,7]
    assert data['configs'][1]['spec1']=='01'
    assert data['configs'][1]['counts']=={'skipped':1}
    assert client.get(path,{'line':3}).data['data']['rows'][0]['target']['readback_price']=='10'
    assert not client.get(path,{'result':'noop'}).data['data']['rows']
    assert not client.get(records,{'sku':'nonexistent'}).data['data']['rows']
    assert client.get(records,{'sku':'ABC-black-L'}).data['data']['rows'][0]['config_count']==2
    assert not client.get(records,{'active':1}).data['data']['rows']


def test_dm(completed):
    from apps.discounts.notice import deliver, schedule, status_for
    from apps.discounts.tasks import notify_executor
    client,batch,_=completed
    with patch.object(notify_executor,'apply_async') as send:
        schedule(batch.pk)
        schedule(batch.pk)
        send.assert_called_once()
        deliver(batch.pk)
        assert status_for([batch.pk])[str(batch.pk)]=='unbound'
        batch.source='sync'
        batch.save()
        schedule(batch.pk)
        send.assert_called_once()

@pytest.mark.parametrize('failures',[0,1,3])
def test_notify_executor_only(completed,failures):
    from apps.discounts.notice import schedule, deliver, status_for
    from apps.integrations.models import FeishuConnection, FeishuIdentity
    from apps.discounts.tasks import notify_executor
    client,batch,_=completed
    FeishuIdentity.objects.create(user=batch.user,tenant=batch.tenant,open_id='synthetic-recipient')
    FeishuConnection.objects.create(tenant=batch.tenant,enabled=True,created_by=batch.user,updated_by=batch.user,app_id='synthetic')
    with patch('apps.integrations.feishu_delivery.FeishuMessageService') as service,patch.object(notify_executor,'apply_async') as enqueue:
        send=service.return_value.send
        send.side_effect=[RuntimeError()] * failures + ['synthetic']
        from apps.discounts.notice import content
        assert content(batch)
        schedule(batch.pk)
        for _ in range(5):
            deliver(batch.pk)
        assert send.call_count==enqueue.call_count==min(failures+1,3)
        assert all(call.args[1]=='synthetic-recipient' and str(batch.pk) in call.args[3]['text'] and call.args[4]==f'discount:{batch.pk}' for call in send.call_args_list)
        assert status_for([batch.pk])[str(batch.pk)]==('failed' if failures==3 else 'sent')


@pytest.mark.parametrize('platform',['tiktok','lazada','shopee'])
def test_no_notification_sync_or_preview(shop,platform):
    from apps.discounts.notice import schedule, status_for
    user,store,_=shop
    for source in ['preview_read','sync','verify','manage']:
        b=Batch.objects.create(tenant=user.tenant,user=user,request_id=uuid.uuid4(),platform=platform,source=source,status='succeeded')
        schedule(b.pk)
        assert not status_for([b.pk])


@pytest.mark.parametrize('current,sku,status', [
    ('10','ABC-black-L','succeeded'), ('11','ABC-black-L','changed'),
    ('20','ABC-black-L','noop'), ('10','ABC-red-L','changed'),
])
def test_restore_requires_confirmed_scope(shop, current, sku, status):
    user, store, client = shop
    auth = authorize(user, store)
    batch = make_batch(user, store, 'succeeded')
    attempt = batch.attempts.get()
    attempt.target.update(op='price', source_scope='quick', currency='PHP', auth_id=auth.pk,
                          product_id='1', sku_id='2', external_id='3', seller_sku='ABC-black-L',
                          before={'original_price':'30','price':'20'}, after={'original_price':'30','price':'10'},
                          readback_price='10')
    attempt.save()
    data = dict(source='restore', batch_id=str(batch.pk), request_id=str(uuid.uuid4()), attempt_ids=[attempt.pk])
    submit = url.replace('batches/', 'submit/')
    for extra in [{'price':'1'}, {'attempt_ids':[]}, {'attempt_ids':[attempt.pk,attempt.pk]}]:
        assert client.post(submit, {**data, **extra}, format='json').status_code == 400
    for _ in range(2):
        assert client.post(submit, data, format='json').status_code == 202
    child = Batch.objects.get(parent=batch, source='restore')
    meta = dict(status='ongoing', kind='FIXED_PRICE', product_level='VARIATION')
    item = dict(product_id='1', sku_id='2', seller_sku=sku, original_price='30', price=current)
    with patch('apps.discounts.services.DiscountAdapter') as adapter:
        fake = adapter.return_value
        fake.platform = 'shopee'
        fake.detail_for_targets.side_effect = [(meta, [item]), (meta, [{**item, 'price':'20'}])]
        fake.write_prices.return_value = set()
        run_batch(child.pk)
        result = child.attempts.get()
        assert result.status == status
        assert fake.write_prices.call_count == int(status == 'succeeded')
        if status == 'succeeded':
            assert result.target['readback_price'] == '20'


def test_failure_filters_overlap_and_keep_original_lines(shop):
    from apps.discounts.records import detail_filter
    user, store, _ = shop
    batch = make_batch(user, store, "failed")
    batch.attempts.update(message="平台逐项拒绝", target={"rows": [5], "after": {"price": "239"}, "readback_price": "495"})
    Attempt.objects.create(batch=batch, store=store, status="failed", message="写前核对失败，未提交。HTTP 429", target={"rows": [2]})
    Attempt.objects.create(batch=batch, store=store, status="conflict", message="配置冲突", target={"rows": [2, 4]})
    Attempt.objects.create(batch=batch, store=store, status="noop", target={"rows": [1]})
    for key, line in [("difference", 5), ("rejected", 5), ("limit", 2), ("conflict", 4)]:
        assert detail_filter(batch.attempts.all(), {"result": "reason:" + key, "line": str(line)}).count() == 1
    assert detail_filter(batch.attempts.all(), {"result": "reason:all"}).count() == 3
