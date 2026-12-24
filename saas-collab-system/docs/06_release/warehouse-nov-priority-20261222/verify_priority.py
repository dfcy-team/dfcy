from pathlib import Path
import ast
from types import SimpleNamespace as Obj
from django.conf import settings
settings.configure(DATABASES={'default':{'ENGINE':'django.db.backends.sqlite3','NAME':':memory:'}},USE_TZ=True)
import django
django.setup()
from django.db import models,connection,connections
from django.db.models import Q,Exists,OuterRef
from django.utils import timezone
from datetime import timedelta
class Row(models.Model):
 class Meta:
  abstract=True
  app_label='test'
class Order(Row):
 created_at_utc=models.DateTimeField(default=timezone.now)
 store_id=models.IntegerField()
 external_order_id=models.CharField(max_length=30)
class Lookup(Row):
 checked_at=models.DateTimeField(null=True)
 snapshot_at=models.DateTimeField(null=True)
 order=models.ForeignKey(Order,on_delete=models.CASCADE)
 status=models.CharField(max_length=20)
 lease_until=models.DateTimeField(null=True)
class WarehouseOutboundLine(Row):
 lookup_id=models.IntegerField()
class WarehouseCostPosting(Row):
 order_id=models.IntegerField()
 event=models.CharField(max_length=20,default='outbound')
 void=models.BooleanField(default=False)
 amount=models.IntegerField(null=True)
class ShopeeSettlementPosting(Row):
 store_id=models.IntegerField()
 external_order_id=models.CharField(max_length=30)
 business_date=models.DateField()
with connection.schema_editor() as e:
 for t in (Order,Lookup,WarehouseOutboundLine,WarehouseCostPosting,ShopeeSettlementPosting):e.create_model(t)
for name in ['warehouse_order_admission','warehouse_unified']:
 tree=ast.parse(Path('candidate',name+'.py').read_text(encoding='utf8'))
 for f in tree.body:
  if isinstance(f,ast.FunctionDef) and f.name in ('_second_slot','_november_candidates','_november_ids','_priority_ids','_priority_pool'):
   exec(ast.unparse(f),globals())
import sys
sys.modules['apps.finance.models']=sys.modules[__name__]
sys.modules['apps.sales_management.outbound_movements']=sys.modules[__name__]
now=timezone.now()
for i in range(1,14):
 o=Order.objects.create(store_id=30,external_order_id=str(i))
 Lookup.objects.create(order=o,status='running' if i in [2,3,4] else 'pending',lease_until=now+timedelta(minutes=1) if i==4 else now-timedelta(minutes=1) if i in [2,3] else None)
 if i not in [2,5]:
  ShopeeSettlementPosting.objects.create(store_id=31 if i==6 else 30,external_order_id=str(i),business_date='2026-10-31' if i==7 else '2026-11-05')
 if i in [8,9,10,11,12]:WarehouseCostPosting.objects.create(order_id=i,void=i==9,event='return' if i==10 else 'outbound',amount=None if i==11 else 0 if i==12 else -8)
eligible=Lookup.objects.exclude(pk=13).filter(Q(lease_until=None)|Q(lease_until__lte=now))
assert set(_november_ids(eligible,[30]))=={1,3,9,10,11,12}
WarehouseOutboundLine.objects.create(lookup_id=12)
Lookup.objects.filter(pk=11).update(snapshot_at=now)
assert set(_november_ids(eligible,[30]))=={1,3,9,10}
WarehouseOutboundLine.objects.all().delete()
Lookup.objects.filter(pk=11).update(snapshot_at=None)
assert _priority_ids(eligible,[30],True,now-timedelta(days=30))[:2]==[2,3]
assert _priority_ids(eligible,[30],False)==[2,3]
assert _second_slot(('PH',21),[('MY',30)],4096)
for other in [[('PH',22)],[('MY',21)],[('MY',30),('TH',22)],[('',30)],[(None,22)]]:
 assert not _second_slot(('PH',21),other,4096)
assert not _second_slot(('PH',21),[('MY',30)],300)
assert not _second_slot(('RU',50),[('MY',30)],4096)
print('priority, scope, lease, cost, concurrency checks passed')
import os
from unittest.mock import MagicMock
tree=ast.parse(Path('candidate/warehouse_order_admission.py').read_text())
for fn in tree.body:
 if isinstance(fn,ast.FunctionDef) and fn.name=='warehouse_slot_available':
  exec(ast.unparse(fn),globals())
SyncSchedulerHeartbeat=MagicMock()
SyncRun=MagicMock()
SyncScheduleDispatch=MagicMock()
job=Obj(pk=322,resource_type='warehouse_order_history_lookup',warehouse_authorization=Obj(warehouse=Obj(country_code='PH')),integration_config_id=21)
def probe(runs,dispatches,failed=False,mem=3000,clear=True,retrying=False):
 global _available_mib, _database_clear
 _database_clear=lambda:clear
 _available_mib=lambda:mem
 active=MagicMock()
 active.exists.return_value=bool(runs)
 active.filter.return_value.exists.return_value=retrying
 active.values_list.return_value=runs
 queued=MagicMock()
 queued.exists.return_value=bool(dispatches)
 queued.values_list.return_value=dispatches
 SyncScheduleDispatch.objects.filter.return_value=queued
 failure=MagicMock()
 failure.exists.return_value=failed
 SyncRun.objects.filter.side_effect=lambda *args,**kw:failure if 'finished_at__gte' in kw else active
 return warehouse_slot_available(job,reservation_reentry=True)
os.environ.pop('WAREHOUSE_CROSS_COUNTRY_SLOTS',None)
assert probe([],[]) and not probe([('MY',30)],[])
os.environ['WAREHOUSE_CROSS_COUNTRY_SLOTS']='2'
assert probe([('MY',30)],[]) and probe([],[('TH',22)])
assert not probe([('MY',30)],[],failed=True)
assert not probe([('MY',30)],[],mem=500)
assert not probe([('MY',30)],[('TH',22)])
assert not probe([],[('PH',21)])
assert not probe([('RU',50)],[])
print('admission guard checks passed')
for i in range(14,225):
 o=Order.objects.create(store_id=30,external_order_id=str(i))
 Lookup.objects.create(order=o,status='pending')
 ShopeeSettlementPosting.objects.create(store_id=30,external_order_id=str(i),business_date='2026-11-05')
assert len(_november_ids(eligible,[30]))==100
assert len(_priority_ids(eligible,[30],True,now-timedelta(days=30)))<=108
print('batch bound passed')

Order.objects.filter(pk__in=[1,2,5]).update(created_at_utc=now-timedelta(days=60))
pool=_priority_pool(eligible,now,now-timedelta(days=30),True)
ids=_priority_ids(pool,[30],True,now-timedelta(days=30))
assert 1 in ids and 2 not in ids and 5 not in ids and 3==ids[0]
Order.objects.filter(pk=2).update(created_at_utc=now-timedelta(days=12))
daily=_priority_pool(eligible,now,now-timedelta(days=7),False)
assert set(daily.values_list('pk',flat=True))=={2,3}
Lookup.objects.filter(pk=2).update(lease_until=now+timedelta(minutes=5))
assert not daily.filter(pk=2).exists()
print('cross-month, expired and renewed leases passed')

OrderWarehouseLookup=Lookup
for i in range(225,230):
 o=Order.objects.create(store_id=30,external_order_id=str(i),created_at_utc=now-timedelta(days=50))
 ShopeeSettlementPosting.objects.create(store_id=31 if i==225 else 30,external_order_id=str(i),business_date='2026-10-31' if i==226 else '2026-11-02')
 if i==227:WarehouseCostPosting.objects.create(order_id=i,amount=-25)
 if i==228:Lookup.objects.create(order=o,status='matched')
missing=lambda:_november_candidates(Order.objects.filter(created_at_utc__lt=now-timedelta(days=30)),[30,31],discovery=True)
assert missing()==[229]
Lookup.objects.create(order_id=229,status='pending')
assert not missing()
print('missing cross-month discovery and replay passed')
assert not probe([('MY',30)],[],clear=False)
assert not probe([('MY',30)],[],retrying=True)
print('lock pressure and retry backoff passed')
from unittest.mock import patch
from django.db import OperationalError
for fn in tree.body:
 if isinstance(fn,ast.FunctionDef) and fn.name=='_database_clear':
  exec(ast.unparse(fn),globals())
with patch.object(connection,'vendor','mysql'),patch.object(connection,'cursor',side_effect=OperationalError('probe')):
 assert not _database_clear()
print('database probe fail-closed passed')

# Recovery slots are bounded and renewed leases must not be selected twice.
batch=[]
for i in range(9):
 o=Order.objects.create(store_id=30,created_at_utc=now-timedelta(days=10),external_order_id=str(i))
 batch.append(Lookup.objects.create(order=o,status='running',lease_until=now-timedelta(hours=1)).pk)
start=now-timedelta(days=7)
pool=_priority_pool(Lookup.objects.filter(pk__in=batch),now,start,False)
assert _priority_ids(pool,[30],False,start)==batch[:8]
Lookup.objects.filter(pk=batch[0]).update(lease_until=now+timedelta(minutes=10))
assert _priority_ids(pool,[30],False,start)==batch[1:]
print('bounded expired lease retry passed')

if '--retry' in sys.argv:
 for field in ('next_query_at','polling_until'):
  with connection.schema_editor() as editor:
   Lookup.add_to_class(field,models.DateTimeField(null=True))
   editor.add_field(Lookup,Lookup._meta.get_field(field))
 def partial(age,due=-1,until=1):
  order=Order.objects.create(store_id=30,created_at_utc=now-timedelta(days=age))
  return Lookup.objects.create(order=order,status='partial',checked_at=now,
      next_query_at=now+timedelta(minutes=due),polling_until=now+timedelta(minutes=until)).pk
 old=partial(8)
 recent=partial(2)
 partial(15)
 partial(8,due=1)
 partial(8,until=0)
 permitted=Lookup.objects.all()
 window_start=now-timedelta(days=7)
 for daily in (True,False):
  exec(Path('candidate/retry.py').read_text())
  assert set(retry.values_list('pk',flat=True))==({old,recent} if daily else {recent})
 print('due retry, history scope and deadlines passed')
