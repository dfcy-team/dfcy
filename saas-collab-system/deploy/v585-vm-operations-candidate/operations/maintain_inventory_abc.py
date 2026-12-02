"""Publish daily ABC snapshots and process explicit rebuild requests."""
import fcntl
import json
import subprocess
from datetime import datetime, timezone

lock = open("/var/lock/saas-inventory-abc.lock", "a")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print(json.dumps({'status':'deferred_lock_busy','retry':'next_scheduled_tick'}),flush=True)
    raise SystemExit(0)

prepare = r"""
import json
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.db import transaction
from django.utils import timezone
from django.db.models import Exists, OuterRef
from apps.masterdata.models import CountrySiteMaster, StoreMaster, InventoryABCRun, InventoryObservationSettings
active_codes = StoreMaster.objects.filter(tenant_id=1,status='active').values('country_code')
InventoryABCRun.objects.filter(tenant_id=1,status='queued').exclude(country__country_code__in=active_codes).update(status='failed',issues=['no_active_sales_store'],completed_at=timezone.now())
settings = InventoryObservationSettings.objects.filter(tenant_id=1).first()
if settings and not settings.abc_enabled:
    InventoryABCRun.objects.filter(tenant_id=1, status='queued').update(status='failed', issues=['abc_disabled'], completed_at=timezone.now())
    print(json.dumps({'enabled':False,'queued':0}))
else:
    stores=StoreMaster.objects.filter(tenant_id=1,status='active',country_code__iexact=OuterRef('country_code'))
    countries=CountrySiteMaster.objects.filter(tenant_id=1,status='active').annotate(has_store=Exists(stores)).filter(has_store=True)
    queued=0
    for country in countries:
        try:
            zone=ZoneInfo(country.timezone)
        except (ValueError,ZoneInfoNotFoundError):
            continue
        local=timezone.now().astimezone(zone)
        if (local.hour,local.minute)<(8,10):
            continue
        cutoff=local.date()-timedelta(days=1)
        with transaction.atomic():
            CountrySiteMaster.objects.select_for_update().get(pk=country.pk)
            runs=InventoryABCRun.objects.filter(tenant_id=1,country=country,cutoff_date=cutoff)
            if runs.filter(status__in=['ready','partial','queued','building']).exists():
                continue
            attempts=list(runs.filter(config__source='daily').values_list('created_at',flat=True))
            if len(attempts)>=3 or any(value.astimezone(zone).hour==local.hour for value in attempts):
                continue
            InventoryABCRun.objects.create(tenant_id=1,country=country,cutoff_date=cutoff,config={'source':'daily'})
            queued+=1
    print(json.dumps({'enabled':True,'queued':queued}))
"""
started = datetime.now(timezone.utc)
result = subprocess.run(["docker", "exec", "production-backend-1", "python", "manage.py", "shell", "-c", prepare], capture_output=True, text=True, timeout=45)
if result.returncode:
    print(json.dumps({"time":started.isoformat(),"phase":"queue","exit_code":result.returncode,"error":result.stderr[-1500:]}), flush=True)
    raise SystemExit(result.returncode)
result = subprocess.run(["docker", "exec", "production-backend-1", "timeout", "-k", "10s", "240s", "python", "manage.py", "rebuild_inventory_abc", "--tenant-id", "1", "--queued-only"], capture_output=True, text=True, timeout=270)
print(json.dumps({"time":started.isoformat(),"exit_code":result.returncode,"summary":result.stdout.strip(),"error":result.stderr[-1500:]}), flush=True)
if result.returncode in (124,137):
    cleanup="from django.utils import timezone;from apps.masterdata.models import InventoryABCRun;InventoryABCRun.objects.filter(tenant_id=1,status='building').update(status='failed',issues=['worker_timeout'],completed_at=timezone.now())"
    subprocess.run(["docker","exec","production-backend-1","python","manage.py","shell","-c",cleanup],capture_output=True,timeout=45)
raise SystemExit(result.returncode)
