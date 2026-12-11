import json
from types import SimpleNamespace
import pytest
from tests.test_discounts import shop
from apps.discounts.sync_checkpoint import SyncCheckpoint

class Manager:
    def __init__(self):self.writes=[];self.fail_next=False
    def filter(self,**kw):return self
    def update(self,**kw):
        if self.fail_next:self.fail_next=False;raise RuntimeError('synthetic storage error')
        self.writes.append(json.loads(json.dumps(kw['target'])));return 1

def make():
    manager=Manager()
    class Attempt:
        objects=manager
        pk=1
    a=Attempt();a.target={'op':'sync'};return a,SyncCheckpoint(a),manager

def test_unchanged_payload_is_not_written_twice():
    a,c,m=make();c.save();c.save();assert len(m.writes)==1

def test_state_and_non_checkpoint_changes_are_both_persisted():
    a,c,m=make();c.save();c.state['page']=2;c.save();c.save();a.target['validation']={'status':'passed'};c.save();c.save()
    assert len(m.writes)==3 and m.writes[-1]==a.target

def test_failed_write_is_not_marked_saved():
    a,c,m=make();m.fail_next=True
    with pytest.raises(RuntimeError):c.save()
    c.save();assert len(m.writes)==1

def test_new_slice_does_not_assume_previous_instance_saved_it():
    a,c,m=make();c.save();SyncCheckpoint(a).save();assert len(m.writes)==2

def test_progress_change_inside_nested_item_is_not_lost():
    a,c,m=make();c.state['detail']={'items':[{'sku_id':'1','price':None}]};c.save();c.state['detail']['items'][0]['price']='9';c.save();assert m.writes[-1]['checkpoint']['detail']['items'][0]['price']=='9'


def test_outer_rollback_does_not_leave_false_saved_signature(shop,transactional_db):
    import uuid
    from django.db import transaction
    from apps.discounts.models import Attempt,Batch
    user,store,_=shop
    batch=Batch.objects.create(tenant=user.tenant,user=user,platform='shopee',source='sync',request_id=uuid.uuid4())
    attempt=Attempt.objects.create(batch=batch,store=store,target={'op':'sync'})
    checkpoint=SyncCheckpoint(attempt);checkpoint.save()
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            checkpoint.state['page']=2;checkpoint.save()
            raise RuntimeError('synthetic rollback')
    assert Attempt.objects.get(pk=attempt.pk).target['checkpoint']['page']==1
    checkpoint.save()
    assert Attempt.objects.get(pk=attempt.pk).target['checkpoint']['page']==2
