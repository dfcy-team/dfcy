"""Native schedule dispatcher; successful daily keys are never recalculated."""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import fcntl, json, subprocess, sys, os
sys.stdout.reconfigure(line_buffering=True)
now = datetime.now(ZoneInfo('Asia/Shanghai'))
batch_day = date.fromisoformat(os.environ.get('SAAS_REPLENISHMENT_DAY') or now.date().isoformat())
if (now.date() - batch_day).days not in (0, 1):
    raise ValueError('Invalid daily business day')
if not time(2, 30) <= now.time() < time(7, 30):
    print(json.dumps({'status': 'before_daily_window'}))
    raise SystemExit(75)
locks = []
for path, mode in [('/var/lock/saas-replenishment-daily.lock', fcntl.LOCK_EX)]:
    stream = open(path, 'a')
    try:
        fcntl.flock(stream, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'status': 'busy_retry_next_tick'}))
        raise SystemExit(0)
    locks.append(stream)
deployment_lock = open('/var/lock/dfcy-production-deploy.lock', 'a')
while True:
    try:
        fcntl.flock(deployment_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if not time(2, 30) <= datetime.now(ZoneInfo('Asia/Shanghai')).time() < time(7, 30):
            raise SystemExit('Daily window exhausted waiting for deployment lock')
        print(json.dumps({'status': 'waiting_for_deployment_or_backup'}), flush=True)
        import time as wait_clock
        wait_clock.sleep(30)
subprocess.run(['systemctl', 'start', 'saas-replenishment-worker.service'], check=True, timeout=120)
import atexit, signal
def stop_worker():
    subprocess.run(['systemctl', 'stop', 'saas-replenishment-worker.service'], timeout=60)
atexit.register(stop_worker)
def terminate(signum, frame):
    raise SystemExit(128 + signum)
signal.signal(signal.SIGTERM, terminate)

RECOVERY_PREAMBLE = "from datetime import timedelta as _daily_delta\nfrom django.db import transaction as _daily_tx\nfrom django.db.models import Q as _daily_Q\nfrom django.utils import timezone as _daily_tz\nfrom apps.supply_chain.models import ReplenishmentCalculationJob as _DailyJob\nfrom apps.supply_chain import replenishment_jobs as _daily_jobs\n_daily_now = _daily_tz.now()\n_daily_stale = _daily_now - _daily_delta(seconds=60)\n_daily_recover_ids = list(_DailyJob.objects.filter(config__daily__day=RECOVERY_BUSINESS_DAY, hard_deadline__gt=_daily_now, updated_at__lte=_daily_stale).filter(_daily_Q(status='queued') | _daily_Q(status='running') & (_daily_Q(lease_expires_at__isnull=True) | _daily_Q(lease_expires_at__lte=_daily_now))).order_by('created_at').values_list('pk',flat=True)[:20])\nfor _daily_pk in _daily_recover_ids:\n    with _daily_tx.atomic():\n        _daily_job = _DailyJob.objects.select_for_update().filter(pk=_daily_pk).first()\n        if not _daily_job or _daily_job.hard_deadline <= _daily_now or _daily_job.updated_at > _daily_stale:\n            continue\n        if not (_daily_job.status == 'queued' or (_daily_job.status == 'running' and (_daily_job.lease_expires_at is None or _daily_job.lease_expires_at <= _daily_now))):\n            continue\n        _DailyJob.objects.filter(pk=_daily_pk).update(updated_at=_daily_now)\n        _daily_tx.on_commit(lambda pk=_daily_pk: _daily_jobs._dispatch_followup(pk))\n"
source = (
    "import json,signal\nsignal.alarm(540)\nRECOVERY_BUSINESS_DAY="
    + repr(batch_day.isoformat()) + "\n" + RECOVERY_PREAMBLE
    + """
from apps.supply_chain.daily_replenishment import generate_daily_replenishments
active = _DailyJob.objects.filter(
    config__daily__day=RECOVERY_BUSINESS_DAY,
    hard_deadline__gt=_daily_now,
    status__in=['queued', 'running'],
).exists()
summary = {'queued': 1} if active else generate_daily_replenishments(
    limit=1, business_day=RECOVERY_BUSINESS_DAY)
print('DAILY_RESULT=' + json.dumps(summary, default=str))
"""
)
# One scheduled update may submit its dimensions in waves while the existing
# worker capacity drains. Completed keys are reused, never recomputed.
import time as clock_time
for _ in range(45):
    worker = subprocess.run(
        ['docker', 'inspect', '--format', '{{.State.Running}}', 'production-replenishment-daily'],
        capture_output=True, text=True, timeout=5,
    )
    if worker.returncode == 0 and worker.stdout.strip() == 'true':
        break
    clock_time.sleep(2)
else:
    raise SystemExit('Dedicated replenishment container did not start')

while time(2, 30) <= datetime.now(ZoneInfo("Asia/Shanghai")).time() < time(7, 30):
    with open('/var/lock/dfcy-production-deploy.lock', 'a') as deployment_lock:
        try:
            fcntl.flock(deployment_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'status':'waiting_for_deployment_or_backup'}),flush=True)
            clock_time.sleep(90)
            continue
        result = subprocess.run(['docker', 'exec', '-i', '-e', 'SAAS_DAILY_REPLENISHMENT_RUN=1', 'production-replenishment-daily', 'python', '-B', 'manage.py', 'shell'], input=source.encode(), capture_output=True, timeout=600)
    try:
        stats = subprocess.run(
            ['docker', 'stats', '--no-stream', '--format', '{{.CPUPerc}}',
             'production-replenishment-daily'],
            capture_output=True, text=True, timeout=5,
        )
        cpu = stats.stdout.strip()
        if stats.returncode == 0 and cpu.endswith('%'):
            print(json.dumps({'worker_cpu_pct': float(cpu[:-1]), 'cpu_quota_cores': 0.75}))
    except (subprocess.TimeoutExpired, ValueError):
        pass
    summary = None
    for line in result.stdout.decode(errors='replace').splitlines():
        if line.startswith('DAILY_RESULT='):
            print(line, flush=True)
            summary = json.loads(line.split('=',1)[1])
    if result.returncode or summary is None:
        print(json.dumps({'status': 'dispatch_failed', 'returncode': result.returncode}), flush=True)
        raise SystemExit(1)
    if summary.get('reason'):
        print(json.dumps({'status': 'daily_generation_skipped', 'reason': summary['reason']}))
        raise SystemExit(1)
    if not summary.get('has_more') and not summary.get('pending') and not summary.get('queued'):
        if summary.get('failed_dimensions') or summary.get('errors'):
            print(json.dumps({'status':'daily_dimensions_incomplete'}),flush=True)
            raise SystemExit(1)
        raise SystemExit(0)
    clock_time.sleep(90)
print(json.dumps({'status':'daily_submission_window_exceeded'}),flush=True)
raise SystemExit(1)

