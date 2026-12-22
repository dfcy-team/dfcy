import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from tests.test_discounts import shop, authorize, item
from apps.discounts.models import Activity, Attempt, Batch
from apps.discounts.services import run_batch, sync
from apps.discounts.sync_state import SyncLease, store_sync_states


def result(user, store, *, status='succeeded', age=0, validation=None):
    batch=Batch.objects.create(tenant=user.tenant,user=user,platform='shopee',source='sync',request_id=uuid.uuid4(),status=status)
    return Attempt.objects.create(batch=batch,store=store,status=status,finished_at=timezone.now()-timedelta(hours=age),target={'op':'sync','validation':validation or {'status':'passed','checked_at':timezone.now().isoformat(),'message':'读取验证通过'}})


def test_latest_validation_survives_a_page_of_newer_progress_only_rows(shop):
    user,store,_=shop
    first=result(user,store,validation={'status':'passed'})
    Attempt.objects.bulk_create([
        Attempt(batch=first.batch,store=store,status='succeeded',target={'op':'sync'})
        for _ in range(201)
    ])
    state=store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]
    assert state['validation']=={'status':'passed'}


def test_empty_success_is_fresh_without_activity_rows(shop):
    user,store,_=shop;result(user,store)
    state=store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]
    assert not state['stale'] and state['last_success_at'] and not Activity.objects.exists()


@pytest.mark.parametrize('age,stale',[(23.99,False),(24,True),(25,True)])
def test_rolling_24_hours(shop,age,stale):
    user,store,_=shop;result(user,store,age=age)
    assert store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]['stale'] is stale


def test_failure_does_not_advance_success_clock(shop):
    user,store,_=shop;first=result(user,store,age=25);result(user,store,status='failed')
    state=store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]
    assert state['stale'] and state['last_success_at']==first.finished_at and state['status']=='failed'


def test_workspace_true_verification_and_tenant_scope(shop):
    user,store,client=shop;authorize(user,store);result(user,store)
    response=client.get('/api/internal/marketing/discounts/shopee/workspace/')
    assert response.status_code==200
    row=response.data['data']['rows'][0]
    assert row['authorization']['validated'] is True and row['authorization']['label']=='读取验证通过'
    assert not row['sync']['stale']
    assert store_sync_states(user.tenant,'lazada',[store.pk])=={}


def test_pending_sync_is_deduplicated(shop):
    user,store,_=shop;authorize(user,store)
    first=sync(user,'shopee',[store.pk],uuid.uuid4());second=sync(user,'shopee',[store.pk],uuid.uuid4())
    assert first.pk==second.pk and Attempt.objects.count()==1


def test_unauthorized_store_cannot_sync(shop):
    user,store,_=shop
    with pytest.raises(ValidationError):sync(user,'shopee',[store.pk],uuid.uuid4())
    assert not Batch.objects.exists()


def test_shared_lease_is_exclusive_and_owner_checked(db):
    first=SyncLease.claim();assert first is not None and SyncLease.claim() is None
    with patch('apps.discounts.sync_state.Path') as path:
        path.return_value.exists.return_value=False;first.check()
    first.release();second=SyncLease.claim();assert second is not None
    first.release();assert SyncLease.claim() is None
    second.release()


def test_sync_success_records_progress_and_validation(shop):
    user,store,_=shop;authorize(user,store);batch=sync(user,'shopee',[store.pk],uuid.uuid4())
    class ReadOnly:
        platform='shopee'
        def activities(self):
            self.guard();self.read_observer(True,'读取接口通过')
            yield {'external_id':'100','name':'Synthetic','kind':'FIXED_PRICE','product_level':'VARIATION','status':'ongoing','start':None,'end':None},[item()]
    with patch('apps.discounts.services.DiscountAdapter',return_value=ReadOnly()):run_batch(batch.pk)
    row=batch.attempts.get();assert row.status=='succeeded' and row.target['activities']==1 and row.target['items']==1
    assert row.target['validation']['status']=='passed'


def test_failed_sync_keeps_previous_generation(shop):
    user,store,_=shop;authorize(user,store);batch=sync(user,'shopee',[store.pk],uuid.uuid4())
    class Broken:
        platform='shopee'
        def activities(self):
            self.guard();self.read_observer(False,'读取接口失败')
            raise ValidationError('测试失败')
            yield
    with patch('apps.discounts.services.DiscountAdapter',return_value=Broken()):run_batch(batch.pk)
    row=batch.attempts.get();assert row.status=='failed' and row.target['validation']['status']=='failed'
    assert store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]['last_success_at'] is None


def test_original_request_identity_survives_new_pending_batch(shop):
    user,store,_=shop;authorize(user,store);request=uuid.uuid4()
    first=sync(user,'shopee',[store.pk],request)
    first.status='succeeded';first.save(update_fields=['status']);first.attempts.update(status='succeeded')
    second=sync(user,'shopee',[store.pk],uuid.uuid4())
    assert first.pk!=second.pk and sync(user,'shopee',[store.pk],request).pk==first.pk


def test_store_failure_does_not_stop_next_store(shop):
    from apps.masterdata.models import StoreMaster
    user,store,_=shop
    other=StoreMaster.objects.create(tenant=user.tenant,platform=store.platform,code='SP-next',name='Synthetic next',country_code='PH',currency='PHP',timezone='Asia/Manila')
    with patch('apps.discounts.services.authorization'):
        batch=sync(user,'shopee',[store.pk,other.pk],uuid.uuid4())
    seen=[]
    class Reader:
        platform='shopee'
        def __init__(self,current,platform):self.current=current
        def activities(self):
            self.guard();seen.append(self.current.pk)
            if self.current.pk==store.pk:raise ValidationError('Synthetic first failure')
            self.read_observer(True,'读取验证通过')
            return iter([])
    auth=authorize(user,store)
    with patch('apps.discounts.provider.authorization',return_value=auth),patch('apps.discounts.services.DiscountAdapter',Reader):
        run_batch(batch.pk)
    assert seen==[store.pk,other.pk]
    assert list(batch.attempts.order_by('store_id').values_list('status',flat=True))==['failed','succeeded']


def test_host_memory_dip_waits_and_recovers_without_lowering_limit(db):
    lease=SyncLease.claim();messages=[]
    with patch.object(lease,'memory_usage',side_effect=[(700*1024,180*1024),(900*1024,180*1024)]), patch('apps.discounts.sync_state.time.sleep') as sleep:
        lease.check(messages.append)
    assert sleep.call_args.args==(5,)
    assert '内存保护等待' in messages[0] and '恢复' in messages[-1]
    lease.release()


def test_sustained_host_pressure_has_bounded_wait(db):
    from apps.discounts.provider import PlatformFailure
    lease=SyncLease.claim()
    with patch.object(lease,'memory_usage',return_value=(700*1024,180*1024)), patch('apps.discounts.sync_state.time.sleep') as sleep:
        with pytest.raises(PlatformFailure,match='等待60秒'):lease.check()
    assert sleep.call_count==12
    lease.release()


def test_process_memory_over_limit_does_not_wait_or_continue(db):
    from apps.discounts.provider import PlatformFailure
    lease=SyncLease.claim()
    with patch.object(lease,'memory_usage',return_value=(1800*1024,769*1024)), patch('apps.discounts.sync_state.time.sleep') as sleep:
        with pytest.raises(PlatformFailure,match='任务进程内存'):lease.check()
    sleep.assert_not_called();lease.release()


def test_sync_catalogue_cache_reuses_exact_sku_without_reusing_promotion_price(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee');adapter.enrichment_cache={}
    first={**item('0'),'spu':'','original_price':'100'}
    second={**item('0'),'price':'9','purchase_limit':7,'spu':'','original_price':'110'}
    response={'item_list':[{'item_id':1,'item_sku':'ABC','has_model':False,'price_info':[{'original_price':'100'}]}]}
    with patch.object(adapter,'call',return_value=response) as read:
        adapter.enrich([first]);adapter.enrich([second])
    assert read.call_count==1
    assert second['spu']=='ABC' and second['original_price']=='110'
    assert second['price']=='9' and second['purchase_limit']==7


def test_catalogue_cache_is_bounded_and_evicted_sku_is_read_again(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee');adapter.enrichment_cache={}
    with patch.object(adapter,'_enrich') as hydrate:
        adapter.enrich([item(str(n)) for n in range(2001)])
        assert len(adapter.enrichment_cache)==2000
        adapter.enrich([item('0')]);assert hydrate.call_args.args[0][0]['sku_id']=='0'
    assert len(adapter.enrichment_cache)==2000


def test_non_sync_reads_never_enable_catalogue_cache(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee');assert adapter.enrichment_cache is None
    with patch.object(adapter,'_enrich') as hydrate:
        adapter.enrich([item()]);adapter.enrich([item()])
    assert hydrate.call_count==2


def test_failed_catalogue_read_is_not_cached(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee');adapter.enrichment_cache={}
    with patch.object(adapter,'_enrich',side_effect=ValidationError('Synthetic read failed')):
        with pytest.raises(ValidationError):adapter.enrich([item()])
    assert adapter.enrichment_cache=={}


def test_missing_original_price_is_read_fresh_instead_of_taken_from_another_activity(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee');adapter.enrichment_cache={}
    first={**item('0'),'spu':'','original_price':'80'}
    second={**item('0'),'spu':'','original_price':None,'price':'9'}
    response={'item_list':[{'item_id':1,'item_sku':'ABC','has_model':False,'price_info':[{'original_price':'120'}]}]}
    with patch.object(adapter,'call',return_value=response) as read:
        adapter.enrich([first]);adapter.enrich([second])
    assert read.call_count==2
    assert first['original_price']=='80' and second['original_price']=='120' and second['price']=='9'
    assert all('original_price' not in row and 'price' not in row for row in adapter.enrichment_cache.values())


def test_shopee_ended_metadata_without_items_is_unavailable_not_zero(shop):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee')
    data={'discount_id':100,'discount_name':'Synthetic history','status':'expired','end_time':1,'more':False}
    with patch.object(adapter,'call',return_value=data),patch.object(adapter,'enrich') as enrich:
        metadata,items=adapter.detail('100')
    assert metadata['items_available'] is False and items==[]
    enrich.assert_not_called()


@pytest.mark.parametrize('change',[
    {'status':'ongoing'}, {'status':'upcoming'}, {'end_time':4102444800},
    {'end_time':None}, {'more':True}, {'item_list':None}, {'item_list':{}},
])
def test_shopee_malformed_or_active_collection_still_fails(shop,change):
    from apps.discounts.provider import DiscountAdapter
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee')
    data={'discount_id':100,'status':'expired','end_time':1,'more':False,**change}
    with patch.object(adapter,'call',return_value=data):
        with pytest.raises(ValidationError,match='响应不完整'):adapter.detail('100')


def test_unavailable_history_retains_cached_items_and_reports_gap(shop):
    from tests.test_discounts import activity
    user,store,client=shop;authorize(user,store);existing=activity(store);old_item=existing.items.get()
    batch=sync(user,'shopee',[store.pk],uuid.uuid4())
    class History:
        platform='shopee'
        def activities(self):
            self.guard();self.read_observer(True,'读取接口通过')
            yield {'external_id':'100','name':'Synthetic history','kind':'FIXED_PRICE','product_level':'VARIATION',
                   'status':'expired','start':None,'end':1,'items_available':False},[]
    with patch('apps.discounts.services.DiscountAdapter',return_value=History()):run_batch(batch.pk)
    row=batch.attempts.get();existing.refresh_from_db()
    assert row.status=='succeeded' and row.target['unavailable_activities']==1 and '已标注缺口' in row.message
    assert existing.items.get().pk==old_item.pk and existing.items_available is False
    assert not store_sync_states(user.tenant,'shopee',[store.pk])[store.pk]['stale']
    response=client.get('/api/internal/marketing/discounts/shopee/activities/')
    assert response.status_code==200
    found=response.data['data']['rows'][0]
    assert found['items_available'] is False and found['item_count'] is None


def test_manual_sync_retry_resets_previous_progress_and_read_failure(shop):
    from apps.discounts.services import retry
    user,store,_=shop;authorize(user,store)
    parent=sync(user,'shopee',[store.pk],uuid.uuid4())
    parent.status='failed';parent.save(update_fields=['status'])
    parent.attempts.update(status='failed',target={'op':'sync','activities':5,'items':2638,'unavailable_activities':2,'validation':{'status':'failed'}})
    batch=retry(user,'shopee',parent.pk,uuid.uuid4())
    class ReadOnly:
        platform='shopee'
        def activities(self):
            self.guard();self.read_observer(True,'读取接口通过')
            yield {'external_id':'100','name':'Synthetic','kind':'FIXED_PRICE','product_level':'VARIATION','status':'ongoing','start':None,'end':None},[item()]
    with patch('apps.discounts.services.DiscountAdapter',return_value=ReadOnly()):run_batch(batch.pk)
    row=batch.attempts.get()
    assert row.status=='succeeded' and row.target['activities']==1 and row.target['items']==1
    assert row.target['unavailable_activities']==0 and row.target['validation']['status']=='passed'
    assert parent.attempts.get().target['validation']['status']=='failed'


def test_activity_status_then_start_order_is_stable_across_pages_and_sync_times(shop):
    from apps.discounts.services import save_activity
    _,store,client=shop
    entries=[('1','expired',10),('2','ongoing',20),('3','upcoming',30),('4','expired',40),('5','ongoing',50)]
    for external,status,start in entries:
        save_activity(store,'shopee',{'external_id':external,'name':'Synthetic','kind':'FIXED_PRICE','product_level':'VARIATION','status':status,'start':start,'end':start+1},[],uuid.uuid4())
    oldest=Activity.objects.get(external_id='1');Activity.objects.filter(pk=oldest.pk).update(synced_at=timezone.now()+timedelta(days=1))
    found=[]
    for page in [1,2,3]:
        response=client.get('/api/internal/marketing/discounts/shopee/activities/',{'page':page,'page_size':2})
        assert response.status_code==200
        found.extend(row['external_id'] for row in response.data['data']['rows'])
    assert found==['5','2','3','4','1']
    response=client.get('/api/internal/marketing/discounts/shopee/activities/',{'status':'expired'})
    assert [row['external_id'] for row in response.data['data']['rows']]==['4','1']


@pytest.mark.parametrize('status,end,unavailable', [('expired',1,True),('ongoing',1,False),('upcoming',4102444800,False),('expired',None,False)])
def test_historical_item_level_record_does_not_borrow_current_multi_skus(shop,status,end,unavailable):
    from apps.discounts.provider import DiscountAdapter,CatalogueShapeMismatch
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee')
    detail={'discount_id':100,'status':status,'end_time':end,'more':False,'item_list':[{'item_id':1,'item_original_price':'100','item_promotion_price':'20'}]}
    catalog={'item_list':[{'item_id':1,'item_sku':'ABC','has_model':True}]}
    with patch.object(adapter,'call',side_effect=[detail,catalog]):
        if unavailable:
            metadata,items=adapter.detail('100');assert metadata['items_available'] is False and items==[]
        else:
            with pytest.raises(CatalogueShapeMismatch):adapter.detail('100')


def test_historical_catalogue_transport_error_is_not_hidden_as_missing_details(shop):
    from apps.discounts.provider import DiscountAdapter,PlatformFailure
    _,store,_=shop;adapter=DiscountAdapter(store,'shopee')
    detail={'discount_id':100,'status':'expired','end_time':1,'more':False,'item_list':[{'item_id':1,'item_promotion_price':'20'}]}
    with patch.object(adapter,'call',side_effect=[detail,PlatformFailure('Synthetic network failure')]):
        with pytest.raises(PlatformFailure):adapter.detail('100')
