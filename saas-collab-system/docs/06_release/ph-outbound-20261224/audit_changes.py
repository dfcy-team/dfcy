import django;django.setup()
from django.utils import timezone
from apps.sales_management.warehouse_order_models import OrderWarehouseLookup as W
from apps.commerce.models import SalesOrder as O
from django.db.models import Q
from datetime import timedelta
now=timezone.now()
print(now)
from apps.sales_management.warehouse_unified import _ph_integrity
from collections import Counter,defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo
z=ZoneInfo('Asia/Shanghai')
I=O._meta.get_field('items').related_model
from apps.commerce.models import WarehouseCatalogueItem
from decimal import Decimal
maps=defaultdict(set)
for wid,src,sku in WarehouseCatalogueItem.objects.filter(tenant_id=1,warehouse__country_code='PH',internal_sku__isnull=False).values_list('warehouse_id','source_sku','internal_sku__sku_code'):
 maps[wid,src.strip()].add(sku)
from apps.commerce.models import InventorySnapshot
from apps.integrations.models import SyncRun
run=SyncRun.objects.filter(sync_job_id=4,sync_job__tenant_id=1,sync_job__warehouse_authorization__warehouse_id=3,status='success').order_by('-finished_at').first()
inventory=defaultdict(set)
if run:
 for src,code in InventorySnapshot.objects.filter(tenant_id=1,warehouse_id=3,source_run=run,internal_sku__tenant_id=1).values_list('source_sku','internal_sku__sku_code'):
  if src and code:inventory[src.strip()].add(code)
print('unique_inventory_keys',sum(len(v)==1 for v in inventory.values()))
from apps.products.models import ProductSKUAlias
aliases=defaultdict(list)
for k,wid,code,start,end in ProductSKUAlias.objects.filter(tenant_id=1,scope_type='warehouse',warehouse__country_code='PH').values_list('alias_code','warehouse_id','sku__sku_code','effective_from','effective_to'):
 aliases[wid,k.strip()].append((code,start,end))
for m in [11,12]:
 q=W.objects.filter(order__tenant_id=1,order__store__country_code='PH',order__normalized_status__in=['fulfilled','completed'],order__created_at_utc__gte=datetime(2026,m,1,tzinfo=z),order__created_at_utc__lt=datetime(2026,12,1,tzinfo=z) if m==11 else now,status='matched')
 since=now-timedelta(hours=4)
 q=q.filter(Q(snapshot_at__gte=since)|Q(order__updated_at_utc__gte=since)|Q(order_id__in=I.objects.filter(updated_at__gte=since).order_by().values('sales_order_id')))
 stats=Counter()
 rows=q.order_by().values_list('order_id','snapshot__packages','warehouse_id','order__created_at_utc').iterator(chunk_size=1000)
 import itertools
 while batch:=list(itertools.islice(rows,1000)):
  lines=defaultdict(list)
  for oid,sku,n,code,parts,price in I.objects.filter(sales_order_id__in=[x[0] for x in batch]).order_by().values_list('sales_order_id','seller_sku','quantity','internal_sku__sku_code','bundle_snapshot__components_payload','sale_unit_price'):
   lines[oid].append((sku,n,code,parts,price))
  for oid,p,wid,ts in batch:
   if wid==3 and p and any(str(t.get('status'))=='9' for t in p):
    stats['orders_with_void_package']+=1
    p=[t for t in p if str(t.get('status'))!='9']
    if not p:
     stats['void_only_review']+=1
     continue
   v=_ph_integrity([(x[0],x[1]) for x in lines[oid]],p)
   # Matching the parent SKU alone does not verify a bundle's components.
   if v=='review_items' or (v=='verified' and any(x[3] is not None for x in lines[oid])):
    if any(x[3] == [] for x in lines[oid]):
     stats['bundle_review']+=1
     continue
    inventory_actual=Counter();inventory_ok=wid==3;expected=Counter();actual=Counter();paid=Counter();bundle=False;zero=False;multi=len(p)>1
    for sku,n,code,parts,price in lines[oid]:
     if parts:bundle=True
     if price==0:zero=True
     for part in parts or [dict(component_sku_code=code or sku,quantity=1)]:
      key=part['component_sku_code'];qty=Decimal(str(part['quantity']))*n
      expected[key]+=qty
      if price!=0:paid[key]+=qty
    for pkg in p:
     for i in pkg['items']:
      sku=i['sku'].strip()
      choices=maps.get((wid,sku),set()) | maps.get((wid,str(i.get('warehouse_sku') or '').strip()),set())
      for item_key in (sku,str(i.get('warehouse_sku') or '').strip()):
       choices=choices | {c for c,lo,hi in aliases[wid,item_key] if (not lo or ts>=lo) and (not hi or ts<hi)}
      refs=inventory.get(sku,set()) | inventory.get(str(i.get('warehouse_sku') or '').strip(),set())
      if len(refs)!=1 or (choices and choices!=refs):inventory_ok=False
      else:inventory_actual[next(iter(refs))]+=Decimal(str(i['quantity']))
      actual[next(iter(choices)) if len(choices)==1 else sku]+=Decimal(str(i['quantity']))
    raw=Counter();alt=Counter()
    for sku,n,*_ in lines[oid]:raw[sku.strip()]+=n
    for pkg in p:
     for i in pkg['items']:alt[str(i.get('warehouse_sku') or '').strip()]+=Decimal(str(i['quantity']))
    if alt==expected:v='warehouse_code_equal'
    elif expected==actual:v='bundle_equal' if bundle else 'mapping_equal'
    elif inventory_ok and expected==inventory_actual:v='inventory_mapping_candidate'
    elif zero and paid==actual:v='zero_price_candidate'
    elif multi:v='multi_review'
    elif raw.keys()==actual.keys() and bundle and sum(expected.values())==sum(actual.values()):v='bundle_parent_count'
    elif raw.keys()==actual.keys():v='same_keys_diff_qty'
    elif expected < actual:v='all_expected_plus_extra'
    elif raw < actual:v='all_seller_plus_extra'
    elif bundle:v='bundle_review'
    elif sum(expected.values())==sum(actual.values()):v='sku_review'
    else:v='more_out' if sum(expected.values())<sum(actual.values()) else 'less_out'
   if v=='incomplete':
    v='missing_packages' if not p else 'missing_tracking' if any(not pack.get('tracking_no') for pack in p) else 'missing_shipped_time' if any(not pack.get('shipped_at_utc') for pack in p) else 'missing_item_fields'
   stats[v]+=1
 print(m,dict(stats),flush=True)