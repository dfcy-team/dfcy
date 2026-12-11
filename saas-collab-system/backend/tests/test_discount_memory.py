import hashlib
import json
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext
from rest_framework.exceptions import ValidationError

from tests.test_discounts import shop, activity, item
from apps.discounts.domain import digest
from apps.discounts.models import Attempt, Batch, Item, Activity
from apps.discounts.services import save_activity, run_batch
from apps.discounts.sync_checkpoint import SyncCheckpoint, SyncSliceExpired


@pytest.mark.parametrize('value', [None, {}, {'unicode':'中文😀'*20000}, {'tuple':(1,2),'decimal':Decimal('1.20')}, {'escaped':'\n\t\\"'*20000}, {'floats':[0.0,-0.0,1e-7,1e20,float('inf'),float('nan')]}])
def test_digest_keeps_exact_existing_bytes(value):
    expected=hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,default=str,separators=(',',':')).encode()).hexdigest()
    assert digest(value)==expected


@pytest.mark.parametrize('char',['a','中','😀'])
def test_checkpoint_utf8_boundary_and_preservation(char):
    updates=[]
    class Manager:
        def filter(self,**kw):return self
        def update(self,**kw):updates.append(kw['target']);return 1
    class FakeAttempt:
        objects=Manager()
        pk=1
        target={}
    attempt=FakeAttempt();attempt.target={};checkpoint=SyncCheckpoint(attempt)
    checkpoint.state['padding']=''
    remaining=8*1024*1024-len(json.dumps(checkpoint.state,ensure_ascii=False).encode())
    width=len(char.encode());checkpoint.state['padding']=char*(remaining//width)+'a'*(remaining%width)
    assert len(json.dumps(checkpoint.state,ensure_ascii=False).encode())==8*1024*1024
    checkpoint.save();assert updates==[attempt.target]
    checkpoint.state['padding']+='a'
    with pytest.raises(ValidationError,match='8MiB'):checkpoint.save()
    assert len(updates)==1


def test_model_construction_stays_in_100_row_chunks(shop):
    _,store,_=shop;a=activity(store)
    rows=[item(sku=str(i)) for i in range(250)]
    metadata={k:getattr(a,k) for k in ['external_id','name','status','kind','product_level','start','end']}
    original=Item.objects.bulk_create;batches=[]
    def save(objs,**kwargs):
        batches.append(len(objs));return original(objs,**kwargs)
    with patch.object(Item.objects,'bulk_create',new=save):saved=save_activity(store,'shopee',metadata,rows,uuid.uuid4())
    assert batches==[100,100,50]
    assert saved.items.count()==250
    assert list(saved.items.order_by('pk').values_list('sku_id',flat=True))==[str(i) for i in range(250)]
    assert saved.revision==digest({'metadata':metadata,'items':sorted(rows,key=lambda i:(i['product_id'],i['sku_id']))})


def test_later_chunk_failure_rolls_back_entire_activity(shop):
    _,store,_=shop;a=activity(store);old_revision=a.revision
    metadata={k:getattr(a,k) for k in ['external_id','name','status','kind','product_level','start','end']};metadata['name']='must rollback'
    original=Item.objects.bulk_create;calls=[]
    def save(objs,**kw):
        calls.append(len(objs))
        if len(calls)==2:raise IntegrityError('synthetic second chunk failure')
        return original(objs,**kw)
    with patch.object(Item.objects,'bulk_create',new=save),pytest.raises(IntegrityError):save_activity(store,'shopee',metadata,[item(sku=str(i)) for i in range(250)],uuid.uuid4())
    a.refresh_from_db();assert a.revision==old_revision and a.name!='must rollback'
    assert list(a.items.values_list('sku_id',flat=True))==['2']


@pytest.mark.parametrize('continue_slice',[False,True])
def test_read_finalizer_does_not_reload_checkpoint_and_releases_scratch(shop,continue_slice):
    user,store,_=shop
    batch=Batch.objects.create(tenant=user.tenant,user=user,platform='shopee',source='sync',request_id=uuid.uuid4())
    attempt=Attempt.objects.create(batch=batch,store=store,target={'op':'sync','checkpoint':{'padding':'x'*200000}})
    adapter=SimpleNamespace(detail_checkpoint={'items':[1]},sync_checkpoint=object(),save_checkpoint=lambda:None,enrichment_cache={'key':'value'})
    result=SyncSliceExpired('synthetic continuation') if continue_slice else None
    def execute(*args):
        if result:raise result
        return 'succeeded','read only fixture'
    with patch('apps.discounts.services.require_stores',return_value=[store]),patch('apps.discounts.services.DiscountAdapter',return_value=adapter),patch('apps.discounts.services.execute_target',side_effect=execute),CaptureQueriesContext(connection) as queries:
        run_batch(batch.pk)
    finalizers=[q['sql'] for q in queries if q['sql'].lstrip().upper().startswith('SELECT') and 'discounts_attempt' in q['sql'] and '."id" IN (' in q['sql'] and '."status" IN (' in q['sql']]
    assert len(finalizers)==1
    assert '."target"' not in finalizers[0].split(' FROM ')[0]
    assert all(getattr(adapter,k) is None for k in ['detail_checkpoint','sync_checkpoint','save_checkpoint','enrichment_cache'])
    attempt.refresh_from_db();assert attempt.target['checkpoint']['padding']=='x'*200000
    assert attempt.status==('queued' if continue_slice else 'succeeded')
    assert not Item.objects.exists()


def test_180_second_slice_budget_still_stops_before_more_reads():
    from unittest.mock import Mock
    from apps.discounts.tasks import _bounded_sync_guard
    from apps.discounts.provider import PlatformFailure
    lease=Mock()
    with patch('apps.discounts.tasks.monotonic',return_value=0):guard=_bounded_sync_guard(lease,180)
    with patch('apps.discounts.tasks.monotonic',return_value=179):guard()
    lease.check.assert_called_once()
    with patch('apps.discounts.tasks.monotonic',return_value=180),pytest.raises(PlatformFailure,match='slice exhausted'):guard()
    lease.check.assert_called_once()
