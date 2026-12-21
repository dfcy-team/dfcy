import uuid
from unittest.mock import patch
import pytest
from tests.test_discounts import shop, item, activity
from apps.discounts.provider import DiscountAdapter
from apps.discounts.services import save_activity
from apps.discounts.sync_checkpoint import SyncCheckpoint
from tests.test_discount_sync_checkpoint import batch_for

@pytest.mark.parametrize('platform',['tiktok','shopee','lazada'])
def test_changed_only(shop,platform):
    _,store,_=shop
    a=activity(store,[item(),item('3')],platform=platform)
    meta={k:getattr(a,k) for k in ('external_id','name','kind','status','start','end','product_level')}
    pk=a.items.get(sku_id='2').pk
    save_activity(store,platform,meta,[item(),item('3',price='15')],uuid.uuid4(),full_sync=True)
    assert a.items.get(sku_id='2').pk==pk
    assert a.items.get(sku_id='3').price==15

@pytest.mark.parametrize("seller",["ABC-black-L","changed"])
def test_tk_bulk(shop,seller):
    user,store,_=shop
    activity(store,platform='tiktok')
    _,at=batch_for(user,store)
    cp=SyncCheckpoint(at)
    adapter=DiscountAdapter(store,'tiktok')
    adapter.sync_checkpoint=cp
    rows=[item()]
    rows[0].update(original_price=None,spec1="",spec2="",seller_sku="")
    with patch.object(adapter,'call',return_value={'products':[{'id':'1','skus':[{'id':'2','seller_sku':seller,'price':{'sale_price':'100'}}]}]}) as call:
        cp.catalogue(adapter,'100',rows,threshold=1)
    assert call.call_count==1
    assert bool(rows[0].get('_catalogue_verified'))==(seller=='ABC-black-L')
    assert rows[0]['price']=='20'

def test_sp_expired(shop):
    user,store,_=shop
    a=activity(store)
    a.status='expired'
    a.save()
    _,at=batch_for(user,store)
    cp=SyncCheckpoint(at)
    rows=[item()]
    rows[0].update(spu="",spec1="",spec2="",seller_sku="")
    cp.catalogue(DiscountAdapter(store,'shopee'),'100',rows)
    assert rows[0]['spec1']=='black'
    assert rows[0]['seller_sku']=='ABC-black-L'


def test_checkpoint_preserves_worker_progress(shop):
    from datetime import timedelta
    from django.utils import timezone

    user, store, _ = shop
    _, attempt = batch_for(user, store)
    cp = SyncCheckpoint(attempt)
    cp.state.update(created_at=(timezone.now() - timedelta(seconds=10)).isoformat(),
                    seen=["1"], total=3, detail={"items": [{}], "checked": 1})
    cp.save()
    attempt.refresh_from_db()
    assert "当前活动1个SKU，已核对1个商品链接" in attempt.message
    assert "余2项，均速" in attempt.message
    assert "预计还需" in attempt.message
