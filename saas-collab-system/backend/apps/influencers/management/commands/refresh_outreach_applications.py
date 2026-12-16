"""One shop/product per invocation. Publish verified daily counts, never raw identities."""
import hashlib
import json
import os
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import redis
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.models import ConnectionCapability, MarketplaceStoreAuthorization, SyncJob, SyncRun
from apps.integrations.net_guard import PlatformHttpClient, _default_transport
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed
from apps.influencers.models import OutreachTask
from apps.influencers.outreach_cycle_scheduler import KEY
from apps.influencers.scopes import filter_queryset

BJ = ZoneInfo("Asia/Shanghai")
FILE = Path(__file__).resolve().parents[2] / "daily_applications.json"


def identity(task):
    return dict(no=task.task_no, shop=task.store.code, product=task.external_product_id,
                start=str(task.started_at.astimezone(BJ)))


def key(task):
    return f"{task.tenant_id}:{task.pk}"


def due(task, saved, now):
    entry = saved.get(key(task), {})
    if any(entry.get(k) != v for k, v in identity(task).items()):
        return True
    report = entry.get("report") or {}
    if task.finalized_at:
        return not (report.get("complete") is True
                    and report.get("finalized") == task.finalized_at.isoformat()
                    and report.get("end") == str(task.finalized_at.astimezone(BJ))[:19])
    end = report.get("end", "")
    return (bool(report.get("finalized")) or end[:10] != now.date().isoformat()
            or (now.strftime("%H:%M") >= "21:05" and end[11:16] < "21:05"))


def collect(fetch, product, now):
    rows, cursors = {}, set()
    cursor = total = None
    deadline = time.monotonic() + 230
    for page in range(1, 201):
        if time.monotonic() >= deadline:
            raise ValueError("Pagination timeout")
        data = fetch(cursor)
        count = data.get("total_count")
        if type(count) is not int or count < 0 or total not in (None, count):
            raise ValueError("unstable total")
        total = count
        items = data.get("sample_applications")
        if not isinstance(items, list):
            raise ValueError("missing applications")
        for row in items:
            who = row["creator"]["creator_open_id"]
            uid, ts = row["id"], row["create_time"]
            if (row["product"]["id"] != product or not isinstance(who, str) or not who.strip()
                    or not isinstance(uid, str) or not uid or type(ts) is not int
                    or not 946684800 <= ts < 4102444800):
                raise ValueError("bad identity or timestamp")
            if rows.setdefault(uid, (ts, who)) != (ts, who):
                raise ValueError("conflicting application")
        cursor = data.get("next_page_token")
        capped = total >= 9999 and page == 199
        if cursor in (None, "") or capped:
            if len(rows) != (9950 if capped else total):
                raise ValueError("incomplete result")
            return [(datetime.fromtimestamp(ts, BJ), who) for ts, who in rows.values()
                    if ts <= now.timestamp()], not capped and total < 9999
        if not isinstance(cursor, str) or cursor in cursors or not items:
            raise ValueError("invalid pagination")
        cursors.add(cursor)
        time.sleep(0.3)
    raise ValueError("page limit")


def aggregate(task, rows, now, complete=True):
    start = task.started_at.astimezone(BJ)
    if task.finalized_at:
        if not start <= task.finalized_at <= now:
            raise ValueError("Invalid completion window")
        now = task.finalized_at.astimezone(BJ)
    days, people = defaultdict(set), set()
    for created, who in rows:
        if start <= created <= now:
            days[created.date()].add(who)
            people.add(who)
    dates = (now.date() - timedelta(days=i) for i in range((now.date() - start.date()).days + 1))
    def label(count):
        if complete:
            return str(count)
        return f"≥{count}" if count else "未核实"

    lines = "\n".join(f"{day}  {label(len(days[day])):>6} 人" for day in dates)
    return dict(**identity(task), report=dict(start=str(start)[:19], end=str(now)[:19],
                                             finalized=task.finalized_at.isoformat() if task.finalized_at else None,
                                             people=str(len(people)) if complete else f"至少 {len(people)}",
                                             lines=lines, complete=complete))


def fetcher(actor, task, client):
    auth = MarketplaceStoreAuthorization.objects.select_related("integration_config").get(
        tenant_id=actor.tenant_id, store_id=task.store_id, platform="tiktok", status="active")
    permission = "integrations.run_live_readonly"
    if ("seller.affiliate_collaboration.read" not in (auth.scopes or [])
            or not ConnectionCapability.objects.filter(authorization=auth, capability_code="AFFILIATE",
                                                       read_enabled=True, status="active").exists()
            or not integration_values_allowed(actor, permission, platform="tiktok",
                                              environment=auth.integration_config.environment,
                                              regions=[auth.region], config_id=auth.integration_config_id,
                                              store_id=auth.store_id)):
        raise ValueError("no authorization")

    def transport(*args, **kwargs):
        response = _default_transport(*args, **kwargs)
        if response.status_code == 429:
            client.set(KEY + "cooldown", "1", ex=600)
        payload = response.json()
        code = str(payload.get("code"))
        if code in ("36009002", "45101004"):
            client.set(KEY + "cooldown", "1", ex=86400 if code == "45101004" else 600)
        return response

    api = TikTokReadonlyClient(auth.integration_config, auth,
                               http_client=PlatformHttpClient(max_retries=0, transport=transport))

    def fetch(cursor):
        query = {"shop_cipher": auth.shop_cipher, "page_size": 50}
        if cursor:
            query["page_token"] = cursor
        return api._request("/affiliate_seller/202508/sample_applications/search", query=query,
                            body={"product_id": task.external_product_id}, method="POST")["data"]
    return fetch


def publish(saved):
    with tempfile.NamedTemporaryFile(dir=FILE.parent, delete=False) as out:
        out.write(json.dumps(saved, ensure_ascii=False).encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, FILE)


def active(actor, now):
    from django.db.models import F, Q

    tasks = OutreachTask.objects.filter(
        Q(status=OutreachTask.Status.IN_PROGRESS, finalized_at__isnull=True)
        | Q(status=OutreachTask.Status.COMPLETED, finalized_at__gte=F("started_at"), finalized_at__lte=now),
        tenant_id=actor.tenant_id, is_deleted=False, started_at__gte=datetime(2026, 11, 1, tzinfo=BJ),
        started_at__lt=now, store__platform__platform_type="tiktok",
    ).exclude(external_product_id="").select_related("store")
    return filter_queryset(actor, tasks, "influencers.outreach.manage").order_by(
        F("finalized_at").desc(nulls_first=True), "-pk")


def refresh(actor, client, now, saved):
    groups = defaultdict(list)
    for task in active(actor, now):
        if task.external_product_id and due(task, saved, now):
            groups[task.store_id, task.external_product_id].append(task)
    if not client:
        return f"due_products={len(groups)}"
    for (store, product), tasks in groups.items():
        if client.exists(KEY + "cooldown"):
            return "cooldown"
        digest = hashlib.sha256(product.encode()).hexdigest()
        mark = f"{KEY}applications:{actor.tenant_id}:{store}:{digest}:{now.date()}"
        if not client.set(mark, "1", nx=True, ex=90000):
            continue
        job = job_for(actor, store)
        if not job or not job.is_enabled or job.schedule_type != "cron":
            continue
        run, created = SyncRun.objects.get_or_create(
            tenant_id=actor.tenant_id, sync_job=job,
            idempotency_key=f"applications:{now.date()}:{digest}",
            defaults=dict(run_id=f"TK-APPLY-{now:%Y%m%d}-{tasks[0].task_no}",
                          status="running", started_at=now, enqueued_at=now,
                          masked_log={"status_filter": "ALL", "task_nos": [t.task_no for t in tasks], "business_date": str(now.date())}))
        if not created:
            continue
        try:
            updated, count, complete = refresh_product(actor, client, now, saved, store, product, tasks)
            run.fetched_count = count
            run.updated_count = len(updated)
            run.skipped_count = len(tasks) - len(updated)
            run.status = "success" if complete else "failed"
            if not complete:
                run.failed_count = 1
                run.error_code = "APPLICATION_PAGE_LIMIT"
                run.masked_error_message = "分页未取完，仅展示下限"
        except Exception as exc:
            run.status = "failed"
            run.failed_count = 1
            run.error_code = "APPLICATION_REFRESH_FAILED"
            run.masked_error_message = str(exc)[:160] if type(exc) is CommandError else type(exc).__name__
            raise
        finally:
            run.finished_at = timezone.now()
            run.save()
            SyncJob.objects.filter(pk=job.pk, is_enabled=True).update(
                last_run_at=run.finished_at, status="failed" if run.status == "failed" else "idle")
        return f"updated={updated}"
    return "idle"


def job_for(actor, store):
    jobs = SyncJob.objects.filter(tenant_id=actor.tenant_id, resource_type="outreach_applications",
                                  store_authorization__store_id=store, store_authorization__status="active",
                                  store_authorization__tenant_id=actor.tenant_id,
                                  store_authorization__platform="tiktok", sync_scope__owner="outreach-nightly")
    return jobs.get() if jobs.exists() else None


def register_jobs(actor, now):
    stores = set(active(actor, now).values_list("store_id", flat=True))
    auths = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=actor.tenant_id, store_id__in=stores, platform="tiktok", status="active")
    existing = set(SyncJob.objects.filter(
        tenant_id=actor.tenant_id, resource_type="outreach_applications", schedule_type="cron",
        sync_scope__owner="outreach-nightly").values_list("store_authorization_id", flat=True))
    registered = 0
    for auth in auths:
        if auth.pk in existing:
            registered += 1
            continue
        job, _ = SyncJob.objects.get_or_create(
            tenant_id=actor.tenant_id, store_authorization=auth, resource_type="outreach_applications",
            defaults=dict(integration_config_id=auth.integration_config_id, schedule_type="cron",
                          is_enabled=True, max_retry_count=0, sync_scope={
                              "owner": "outreach-nightly", "schedule": {"local_time": "21:05",
                                                                        "timezone": "Asia/Shanghai"}}))
        if job.sync_scope.get("owner") != "outreach-nightly" or job.schedule_type != "cron":
            raise CommandError("Conflicting schedule")
        registered += 1
    return registered


def refresh_product(actor, client, now, saved, store, product, tasks):
    expected = {t.pk: identity(t) for t in tasks}
    deadlines = {t.pk: t.finalized_at for t in tasks}
    try:
        rows, complete = collect(fetcher(actor, tasks[0], client), product, now)
    except (APIException, ValueError, KeyError, TypeError, AttributeError,
            MarketplaceStoreAuthorization.DoesNotExist,
            MarketplaceStoreAuthorization.MultipleObjectsReturned) as exc:
        raise CommandError(f"task={tasks[0].pk} retained prior report: {type(exc).__name__}") from None
    updated = []
    for t in active(actor, now).filter(pk__in=expected):
        if t.store_id == store and identity(t) == expected[t.pk] and t.finalized_at == deadlines[t.pk]:
            result = aggregate(t, rows, now, complete)
            prior = saved.get(key(t), {})
            # Do not compare different windows after reopening or correcting a completion date.
            previous = prior.get("report") or {}
            if (all(prior.get(k) == v for k, v in expected[t.pk].items())
                    and previous.get("end", "") <= result["report"]["end"]
                    and previous.get("finalized") in (None, result["report"]["finalized"])):
                old = prior["report"]
                if old["complete"] and not complete:
                    raise CommandError("Retained prior verified report")
                if int(result["report"]["people"].split()[-1]) < int(old["people"].split()[-1]):
                    raise CommandError("Declining lifetime count; retained prior report")
                if old["complete"]:
                    counts = {line.split()[0]: int(line.split()[1])
                              for line in result["report"]["lines"].splitlines()}
                    for line in old["lines"].splitlines():
                        day, number, *_ = line.split()
                        if number.isdecimal() and counts.get(day, -1) < int(number):
                            raise CommandError("Declining daily count; retained prior report")
            saved[key(t)] = result
            updated.append(t.pk)
    if updated:
        publish(saved)
    return updated, len(rows), complete


class Command(BaseCommand):
    help = "Refresh one due TikTok product, including missing final reports since November 2026."

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", type=int, required=True)
        parser.add_argument("--actor-id", type=int, required=True)
        parser.add_argument("--commit", action="store_true")

    def handle(self, *, tenant_id, actor_id, commit, **kwargs):
        actor = get_user_model().objects.get(pk=actor_id, tenant_id=tenant_id, is_active=True)
        if not all(check_user_permission(actor, p) for p in (
                "integrations.run_live_readonly", "influencers.outreach.manage")):
            raise CommandError("Not authorized")
        if not commit:
            return refresh(actor, None, timezone.now().astimezone(BJ), json.loads(FILE.read_bytes()) if FILE.exists() else {})
        with redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=3) as client:
            lock = client.lock(KEY + "collector", timeout=360, blocking_timeout=0)
            if not lock.acquire(blocking=False):
                return "busy"
            try:
                saved = json.loads(FILE.read_bytes()) if FILE.exists() else {}
                now = timezone.now().astimezone(BJ)
                if now.strftime("%H:%M") < "21:05":
                    return "outside nightly window"
                register_jobs(actor, now)
                SyncRun.objects.filter(
                    tenant_id=tenant_id, sync_job__resource_type="outreach_applications",
                    sync_job__sync_scope__owner="outreach-nightly", status="running",
                    started_at__lt=now - timedelta(minutes=6),
                ).update(status="failed", failed_count=1, finished_at=now,
                         error_code="APPLICATION_INTERRUPTED", masked_error_message="上次执行中断，结果未确认")
                return refresh(actor, client, now, saved)
            finally:
                if lock.owned():
                    lock.release()
