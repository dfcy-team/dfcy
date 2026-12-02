"""Bounded, coalesced warning maintenance. One country per invocation."""
import fcntl, subprocess, json
from datetime import datetime, timezone
lock=open('/var/lock/saas-inventory-warnings.lock','a')
try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:
    print(json.dumps({'status':'deferred_lock_busy','retry':'next_scheduled_tick'}),flush=True)
    raise SystemExit(0)
abc_lock=open('/var/lock/saas-inventory-abc.lock','a')
try:fcntl.flock(abc_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:
    print(json.dumps({'status':'deferred_lock_busy','retry':'next_scheduled_tick'}),flush=True)
    raise SystemExit(0)
prepare=r'''
import json,hashlib
from datetime import timedelta
from django.utils import timezone
from django.db import transaction
from django.db.models import Exists,OuterRef
from django.core.serializers.json import DjangoJSONEncoder
from apps.accounts.models import CustomUser
from apps.masterdata.models import CountrySiteMaster,StoreMaster
from apps.alerts.models import InventoryWarningRun
from apps.alerts.warning_snapshot import change_token
from apps.supply_chain.models import ReplenishmentStrategy
from apps.commerce import country_decisions as domain
from apps.sales_management.inventory_queries import latest_country_inventory
now=timezone.now()
InventoryWarningRun.objects.filter(tenant_id=1,status='building',created_at__lt=now-timedelta(minutes=20)).update(status='failed',issues=['worker_timeout'],completed_at=now)
actor=CustomUser.objects.filter(tenant_id=1,is_active=True,user_type='internal',is_superuser=True).order_by('pk').first()
assert actor,'no full-scope worker account'
stores=StoreMaster.objects.filter(tenant_id=1,status='active',country_code__iexact=OuterRef('country_code'))
countries=CountrySiteMaster.objects.filter(tenant_id=1,status='active').annotate(has_store=Exists(stores)).filter(has_store=True,pk__in=ReplenishmentStrategy.objects.filter(tenant_id=1,active=True).values('country_id'))
InventoryWarningRun.objects.filter(tenant_id=1,status='queued').exclude(country__in=countries).update(status='failed',issues=['country_not_ready_for_inventory_warning'],completed_at=now)
for country in countries:
 with transaction.atomic():
  CountrySiteMaster.objects.select_for_update().get(pk=country.pk)
  runs=InventoryWarningRun.objects.filter(tenant_id=1,country=country)
  if runs.filter(status__in=['queued','building']).exists():continue
  last=runs.filter(status__in=['ready','partial']).order_by('-completed_at').first()
  attempt=runs.order_by('-created_at').first()
  if attempt and attempt.created_at>now-timedelta(minutes=30):continue
  facts=list(latest_country_inventory(domain._country_inventory_source(actor,country,now)).order_by('pk').values('pk','source_run_id','warehouse_id','internal_sku_id','available_qty','on_hand_qty'))
  signature=hashlib.sha256(json.dumps(facts,sort_keys=True,cls=DjangoJSONEncoder).encode()).hexdigest()
  if last and last.config.get('inventory_signature')==signature and last.config.get('change_token')==change_token(1,country):continue
  InventoryWarningRun.objects.create(tenant_id=1,country=country,config={'source':'maintenance'})
queued=InventoryWarningRun.objects.filter(tenant_id=1,status='queued').order_by('created_at').values_list('country__country_code',flat=True).first()
print('WARNING_COUNTRY:'+str(queued or ''))
'''
r=subprocess.run(['docker','exec','production-backend-1','python','manage.py','shell','-c',prepare],capture_output=True,text=True,timeout=60)
if r.returncode:
 print(json.dumps({'phase':'prepare','error':r.stderr[-1200:]}),flush=True);raise SystemExit(r.returncode)
country=next((x.split(':',1)[1] for x in r.stdout.splitlines() if x.startswith('WARNING_COUNTRY:')),'')
if not country:print(json.dumps({'status':'idle'}));raise SystemExit(0)
r=subprocess.run(['docker','exec','production-backend-1','nice','-n','10','timeout','-k','10s','300s','python','manage.py','rebuild_inventory_warnings','--tenant-id','1','--country-code',country,'--queued-only'],capture_output=True,text=True,timeout=330)
print(json.dumps({'time':datetime.now(timezone.utc).isoformat(),'country':country,'exit_code':r.returncode,'summary':r.stdout[-1200:],'error':r.stderr[-1500:]}),flush=True)
if r.returncode in (124,137):
 failure="from django.utils import timezone;from apps.alerts.models import InventoryWarningRun;InventoryWarningRun.objects.filter(tenant_id=1,country__country_code="+repr(country)+",status='building').update(status='failed',issues=['worker_timeout'],completed_at=timezone.now())"
 subprocess.run(['docker','exec','production-backend-1','python','manage.py','shell','-c',failure],capture_output=True,timeout=45)
cleanup="""from django.utils import timezone
from apps.alerts.models import InventoryWarningRun
for country_id in InventoryWarningRun.objects.filter(tenant_id=1,status__in=['ready','partial']).values_list('country_id',flat=True).distinct():
 keep=list(InventoryWarningRun.objects.filter(tenant_id=1,country_id=country_id,status__in=['ready','partial']).order_by('-completed_at').values_list('pk',flat=True)[:3])
 InventoryWarningRun.objects.filter(tenant_id=1,country_id=country_id,status__in=['ready','partial']).exclude(pk__in=keep).delete()
"""
subprocess.run(['docker','exec','production-backend-1','python','manage.py','shell','-c',cleanup],capture_output=True,timeout=60)
raise SystemExit(r.returncode)
