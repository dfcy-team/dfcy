import uuid
from unittest.mock import patch
import pytest
from tests.test_discounts import shop, item, authorize, activity, request_for
from apps.discounts.models import Batch
from apps.discounts.services import run_batch

url = '/api/internal/marketing/discounts/shopee/submit/'


def setup_shop(shop):
    user, store, client = shop
    authorize(user, store)
    act = activity(store)
    return client, {**request_for(store, act), 'request_id': str(uuid.uuid4()), 'row_numbers':[3]}


@pytest.mark.parametrize('mode', ['success','noop','unmatched','too_high','changed','uncertain','wrong_product','fail_read'])
def test_direct(shop,mode,django_capture_on_commit_callbacks):
    client, data = setup_shop(shop)
    if mode=='too_high':
        data['configs'][0]['price']='101'
    if mode=='noop':
        data['configs'][0]['price']='20'
    meta = dict(name='Synthetic',kind='FIXED_PRICE',status='ongoing',product_level='VARIATION',start=1,end=2,external_id='100')
    with patch('apps.discounts.services.DiscountAdapter') as adapter, patch('apps.discounts.services.queue') as queue:
        with django_capture_on_commit_callbacks(execute=True):
            result=client.post(url,data,format='json')
        assert result.status_code==202, result.data
        assert client.post(url,data,format='json').status_code==202
        assert not adapter.called and queue.call_count==1
        batch=Batch.objects.get()
        assert batch.source=='quick_check'
        fake=adapter.return_value
        fake.platform='shopee'
        fake.detail_for_rules.return_value=(meta, [] if mode=='unmatched' else [item()])
        if mode=='fail_read':
            fake.detail_for_rules.side_effect=RuntimeError()
        with django_capture_on_commit_callbacks(execute=True):
            run_batch(batch.pk)
        batch.refresh_from_db()
        assert not fake.write_prices.called
        if mode=='fail_read':
            assert batch.status=='failed' and queue.call_count==1
            return
        assert batch.source=='quick', batch.message
        first=batch.attempts.get()
        assert first.target['rows']==[3]
        before=item(price='22' if mode=='changed' else '20')
        if mode=='wrong_product':
            before['seller_sku']='OTHER'
        fake.detail_for_targets.side_effect=[(meta,[before]),(meta,[item(price='11' if mode=='uncertain' else '10')])]
        fake.write_prices.return_value=set()
        run_batch(batch.pk)
        run_batch(batch.pk)
        batch.refresh_from_db()
        row=batch.attempts.get()
        assert row.status==dict(success='succeeded',noop='noop',unmatched='skipped',too_high='blocked',changed='changed',wrong_product='changed',uncertain='uncertain')[mode],row.message
        assert fake.write_prices.call_count==int(mode in ('success','uncertain'))
        assert client.post(url,data,format='json').status_code==202
        assert Batch.objects.count()==1
        if fake.write_prices.called:
            assert row.target['readback_price']==('10' if mode=='success' else '11')
        data['configs'][0]['price']='5'
        assert client.post(url,data,format='json').status_code==400


@pytest.mark.parametrize('bad',[{'row_numbers':[201]},{'row_numbers':[True]},{'targets':[]},{'row_numbers':[]},{'configs':[]}])
def test_bad(shop,bad):
    client, data=setup_shop(shop)
    assert client.post(url,{**data,**bad},format='json').status_code==400
    assert not Batch.objects.exists()

@pytest.mark.parametrize("platform", ["tiktok","lazada"])
@pytest.mark.parametrize("mode", ["success","changed","noop","bad_page","unauthorized"])
def test_other_platforms(shop,platform,mode,django_capture_on_commit_callbacks):
    from types import SimpleNamespace
    from apps.discounts.provider import DiscountAdapter
    from unittest.mock import Mock
    from apps.discounts.direct import enqueue
    from apps.discounts.serializers import PreviewSerializer
    from rest_framework.exceptions import PermissionDenied

    user,store,client=shop
    store.platform.platform_type=platform
    store.platform.save()
    act=activity(store,platform=platform)
    data=request_for(store,act)
    rule=data["configs"][0]
    if platform=="lazada":
        rule.update(activity_ids=[],time_mode="set",start="2026-12-20",end="")
    if mode=="noop":
        rule.update(price="20",time_mode="keep",start="")
    if mode=="unauthorized":
        rule["store_id"]+=100
    serializer=PreviewSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    with patch('apps.discounts.direct.authorization',return_value=SimpleNamespace(pk=1)),patch("apps.discounts.services.queue") as queue,patch("apps.discounts.services.DiscountAdapter") as factory,patch.object(DiscountAdapter,'call',side_effect=AssertionError("no network")):
        if mode=="unauthorized":
            with pytest.raises(PermissionDenied):
                enqueue(user,platform,serializer.validated_data,uuid.uuid4(),[8])
            assert not queue.called
            return
        with django_capture_on_commit_callbacks(execute=True):
            batch=enqueue(user,platform,serializer.validated_data,uuid.uuid4(),[8])
        fake=factory.return_value
        fake.platform=platform
        meta=dict(external_id="1" if platform=="lazada" else "100",status="configured" if platform=="lazada" else "ongoing",kind="FIXED_PRICE",product_level="VARIATION",name="1",start=None,end=None)
        row=item()
        if platform=="lazada":
            row.update(purchase_limit=None,start="2026-12-01",end="2026-12-31")
            fake.lazada_detail.side_effect=lambda x: DiscountAdapter.lazada_detail(fake,x)
            product={"item_id":1,"skus":[{"SellerSku":"ABC-black-L","SkuId":2,"special_price":20,"price":100,"special_from_date":row["start"],"special_to_date":row["end"]}]}
            fake.call.side_effect=[{"products":[{"item_id":n,"skus":[]} for n in range(10,30)],"total_products":21},{"products":[product],"total_products":22 if mode=="bad_page" else 21}]
        else:
            fake.call.return_value={"products":[{"id":"1","skus":[{"id":"2","seller_sku":"ABC-black-L"}]}],"total_count":2 if mode=="bad_page" else 1}
            fake.detail_for_targets.return_value=(meta,[row])
        with django_capture_on_commit_callbacks(execute=True):
            run_batch(batch.pk)
        batch.refresh_from_db()
        target=batch.attempts.get()
        if mode=="bad_page":
            assert batch.status=="failed" and not fake.write_prices.called
            return
        assert batch.source=="quick", (batch.message,target.message)
        assert target.target["rows"]==[8]
        if mode=="noop":
            assert target.status=="noop" and not fake.write_prices.called
            return
        assert target.status=="queued",target.message
        if platform=="lazada":
            assert fake.call.call_args_list[1].kwargs["query"]["offset"]==20
            assert target.target["after"]["end"]==row["end"]
            assert target.target["after"]["start"]=="2026-12-20"
        before={**row,"seller_sku":"WRONG"} if mode=="changed" else row
        reads=[(meta,[before])]*(2 if platform=="tiktok" else 1)+[(meta,[target.target["after"]])]
        (fake.detail_for_targets if platform=="tiktok" else fake.detail).side_effect=reads
        fake.write_prices.return_value=set()
        run_batch(batch.pk)
        target.refresh_from_db()
        assert target.status==("succeeded" if mode=="success" else "changed"),target.message
        assert fake.write_prices.call_count==int(mode=="success")
        if mode=="success":
            assert target.target["readback_price"]=="10"
