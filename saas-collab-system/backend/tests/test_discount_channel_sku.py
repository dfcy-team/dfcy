import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.test import override_settings

from apps.discounts.domain import matches
from apps.discounts.provider import DiscountAdapter, normalized_items
from apps.discounts.services import queue
from apps.discounts.tasks import execute


@pytest.mark.parametrize('platform',['shopee','tiktok','lazada'])
def test_seller_sku_codes_match_without_using_platform_display_names(platform):
    item={'seller_sku':'HYYL510-13-80','spu':'','spec1':'#C','spec2':'80*120cm'}
    assert matches({'spu':'HYYL510','spec1':'13','spec2':'80'},item,platform)
    assert not matches({'spu':'HYYL510','spec1':'#C','spec2':'80*120cm'},item,platform)
    assert not matches({'spu':'HYYL51','spec1':'13','spec2':'80'},item,platform)
    assert not matches({'spu':'HYYL510','spec1':'1','spec2':'80'},item,platform)


@pytest.mark.parametrize('platform',['shopee','tiktok','lazada'])
def test_empty_specs_are_ranges_but_complete_specs_are_exact(platform):
    item={'seller_sku':'HYYL510-13-80'}
    assert matches({'spu':'HYYL510'},item,platform)
    assert matches({'spu':'HYYL510','spec1':'13'},item,platform)
    assert matches({'spu':'HYYL510','spec2':'80'},item,platform)
    assert not matches({'spu':'HYYL510','spec2':'0'},item,platform)
    assert not matches({'spu':'HYYL510','spec1':'13','spec2':'8'},item,platform)
    assert matches({'spu':'HYYL510','spec1':'20','spec2':'150'},{'seller_sku':'HYYL510-20-150\n'},platform)
    assert not matches({'spu':'HYYL510'},{'seller_sku':'','spu':'HYYL510','spec1':'#D'},platform)


def test_missing_model_sku_does_not_borrow_the_parent_spu():
    raw=[{'item_id':1,'item_sku':'HYYL510','model_list':[{'model_id':2,'model_sku':'','model_promotion_price':20}]}]
    rows=normalized_items(raw,'shopee');assert rows[0]['seller_sku']=='' and rows[0]['spu']=='HYYL510'
    a=DiscountAdapter(None,'shopee')
    with patch.object(a,'call',side_effect=[{'item_list':[{'item_id':1,'item_sku':'HYYL510','has_model':True}]},{'model':[{'model_id':2,'model_sku':''}]}]):a.enrich(rows)
    assert rows[0]['seller_sku']==''


@pytest.mark.parametrize('source,expected',[('sync','shopee-flash-sync'),('quick','shopee-flash'),('manage','shopee-flash'),('verify','shopee-flash')])
@override_settings(DISCOUNTS_WORKERS_ENABLED=True)
def test_publish_uses_existing_flash_channels(source,expected):
    batch=SimpleNamespace(pk=uuid.uuid4(),source=source)
    with patch.object(execute,'apply_async') as publish:queue(batch)
    assert publish.call_args.kwargs=={'args':[str(batch.pk)],'queue':expected,'retry':False}


@override_settings(DISCOUNTS_WORKERS_ENABLED=True)
def test_busy_serial_lease_requeues_to_flash_sync_without_touching_business_sync():
    with patch('apps.discounts.models.Batch.objects') as batches,patch('apps.discounts.sync_state.SyncLease.claim',return_value=None),patch.object(execute,'apply_async') as publish:
        batches.filter.return_value.exists.return_value=True
        execute.run(str(uuid.uuid4()))
    assert publish.call_args.kwargs['queue']=='shopee-flash-sync'
    assert publish.call_args.kwargs['countdown']==10 and publish.call_args.kwargs['retry'] is False


def test_existing_execution_budget_guard_remains_effective():
    from apps.discounts.tasks import _bounded_sync_guard
    from apps.discounts.sync_checkpoint import SyncSliceExpired
    from unittest.mock import Mock
    lease=Mock();guard=_bounded_sync_guard(lease,180)
    with patch('apps.discounts.tasks.monotonic',return_value=181):
        with pytest.raises(SyncSliceExpired,match='slice exhausted'):guard()
    lease.check.assert_not_called()
    with patch('apps.discounts.tasks.monotonic',side_effect=[1,2]):guard()
    lease.check.assert_called_once_with(None)
