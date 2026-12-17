"""One shop/product per invocation. Publish verified daily counts, never raw identities."""
import hashlib
import hmac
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
from apps.influencers.scopes import filter_queryset

KEY = "saas-collab:outreach-cycle:v1:"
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


class SlicePending(Exception):
    pass


def collect(fetch, product, now, checkpoint=None, binding=None, secret=None, *, observations=None,
            budget_seconds=180):
    # Persist only keyed digests for application and creator identities.
    # Tokens are credentials. Checkpoints must be private and never logged.
    rows, cursors = {}, set()
    cursor = total = None
    page = 0
    gaps = set()
    resumed = False
    started = now.timestamp()
    if checkpoint is not None:
        state = checkpoint.load()
        if state and state.get("binding") == binding and 0 <= now.timestamp() - state.get("started", 0) < 1800:
            resumed = True
            started = state["started"]
            gaps.update(state.get("gaps", []))
            rows = dict(state["rows"])
            cursors = set(state["cursors"])
            cursor, total, page = state["cursor"], state["total"], state["page"]
        else:
            checkpoint.clear()
    def digest(value):
        if not secret:
            raise ValueError("Missing checkpoint key")
        return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()
    def result(reason=None):
        if checkpoint is not None:
            checkpoint.clear()
        known = [(datetime.fromtimestamp(ts, BJ), who) for ts, who in rows.values()
                 if who is not None and ts <= now.timestamp()]
        if gaps:
            reason = ",".join(sorted(gaps | ({reason} if reason else set())))
        return known, reason is None, reason
    deadline = time.monotonic() + budget_seconds
    while page < 200:
        if time.monotonic() >= deadline:
            if checkpoint is None or not page:
                raise ValueError("Pagination time budget")
            raise SlicePending()
        data = fetch(cursor)
        count = data.get("total_count")
        if type(count) is not int or count < 0 or total not in (None, count):
            if checkpoint: checkpoint.clear()
            raise ValueError("unstable total")
        total = count
        items = data.get("sample_applications")
        if not isinstance(items, list):
            raise ValueError("missing applications")
        for row in items:
            if not isinstance(row, dict):
                gaps.add("INVALID_ROW")
                continue
            uid, ts = row.get("id"), row.get("create_time")
            item = row.get("product")
            if not isinstance(item, dict) or not item.get("id"):
                gaps.add("MISSING_PRODUCT_ID")
                continue
            if item["id"] != product:
                raise ValueError("unexpected product")
            if not isinstance(uid, str) or not uid.strip():
                gaps.add("MISSING_APPLICATION_ID")
                continue
            if type(ts) is not int or not 946684800 <= ts < 4102444800:
                gaps.add("INVALID_CREATE_TIME")
                continue
            creator = row.get("creator")
            if creator is not None and not isinstance(creator, dict):
                raise ValueError("invalid creator")
            who = (creator or {}).get("creator_open_id")
            if who is not None and not isinstance(who, str):
                raise ValueError("invalid creator id")
            who = who if who and who.strip() else None
            if not who:
                gaps.add("MISSING_CREATOR_ID")
            if observations is not None and ts <= now.timestamp():
                observations.append((who, (creator or {}).get("username"), row.get("order_id"), row.get("status")))
            if checkpoint:
                uid = digest("application:" + uid)
                who = digest("creator:" + who) if who else None
            value = [ts, who]
            if list(rows.setdefault(uid, value)) != value:
                if checkpoint: checkpoint.clear()
                raise ValueError("conflicting application")
        if len(rows) > total:
            raise ValueError("too many applications")
        page += 1
        cursor = data.get("next_page_token")
        if total >= 9999 and page >= 199:
            return result("PLATFORM_LIMIT")
        if cursor in (None, ""):
            if len(rows) != total and not gaps:
                raise ValueError("incomplete result")
            if any(who is None for _, who in rows.values()):
                return result("MISSING_CREATOR_ID")
            if total >= 9999:
                return result("PLATFORM_LIMIT")
            # A cursor does not establish a consistent snapshot across invocations.
            return result("CROSS_SLICE_SNAPSHOT_UNVERIFIED" if resumed else None)
        if not isinstance(cursor, str) or cursor in cursors or not items:
            raise ValueError("invalid pagination")
        cursors.add(cursor)
        if checkpoint:
            checkpoint.save(dict(binding=binding, started=started, rows=rows, cursors=list(cursors),
                                 cursor=cursor, total=total, page=page, gaps=sorted(gaps)))
        time.sleep(0.3)
    return result("PLATFORM_LIMIT")


class PrivateCheckpoint:
    def __init__(self, path):
        self.path = path

    def load(self):
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding="utf8"))

    def clear(self):
        self.path.unlink(missing_ok=True)

    def save(self, state):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Only expire our own checkpoint files while holding the collector lock.
        for old in self.path.parent.glob("*.json"):
            if (len(old.stem) == 64 and all(c in "0123456789abcdef" for c in old.stem)
                    and not old.is_symlink() and time.time() - old.stat().st_mtime > 3600):
                old.unlink(missing_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as f:
                json.dump(state, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def aggregate(task, rows, now, complete=True):
    start = task.started_at.astimezone(BJ)
    if task.finalized_at:
        if not start <= task.finalized_at <= now:
            raise ValueError("Invalid completion window")
        now = task.finalized_at.astimezone(BJ)
    days, people = defaultdict(set), set()
    for created, who in rows:
        if start <= created <= now:
            days[created.astimezone(BJ).date()].add(who)
    def label(count):
        if complete:
            return str(count)
        return f"≥{count}" if count else "未核实"

    growth, lines = [], []
    for offset in range((now.date() - start.date()).days + 1):
        day = start.date() + timedelta(days=offset)
        before = len(people)
        people.update(days[day])
        # Missing earlier pages can shift first appearances to another day.
        growth.append({"date": day.isoformat(), "cumulative": len(people),
                       "new": len(people) - before if complete else None})
        lines.append(f"{day}  {label(len(days[day])):>6} 人")
    return dict(**identity(task), report=dict(start=str(start)[:19], end=str(now)[:19],
                                             finalized=task.finalized_at.isoformat() if task.finalized_at else None,
                                             people=str(len(people)) if complete else (f"至少 {len(people)}" if people else "未核实"),
                                             lines="\n".join(reversed(lines)), growth=growth[::-1], complete=complete))


def verified_count(report):
    value = report["people"].split()[-1]
    return 0 if value == "未核实" else int(value)


def daily_counts(lines):
    counts = {}
    for line in lines.splitlines():
        day, number, *_ = line.split()
        number = number.removeprefix("≥")
        if number.isdecimal():
            counts[day] = int(number)
        elif number != "未核实":
            raise CommandError("Invalid prior report; retained prior report")
    return counts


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

    def fetch(cursor, *, pending_only=False):
        if client.exists(KEY + "cooldown"):
            raise CommandError("Shared collection cooldown")
        query = {"shop_cipher": auth.shop_cipher, "page_size": 50}
        if cursor:
            query["page_token"] = cursor
        body = {"product_id": task.external_product_id}
        if pending_only:
            body["status"] = "PENDING"
        response = api._request("/affiliate_seller/202508/sample_applications/search", query=query,
                                body=body, method="POST")
        if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
            raise CommandError("MISSING_RESPONSE_DATA")
        return response["data"]
    fetch.pending = lambda cursor: fetch(cursor, pending_only=True)
    fetch.binding = (auth.pk, auth.integration_config_id, auth.shop_cipher)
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
        | Q(status=OutreachTask.Status.COMPLETED, started_at__gte=datetime(2026, 11, 1, tzinfo=BJ),
            finalized_at__gte=F("started_at"), finalized_at__lte=now),
        tenant_id=actor.tenant_id, is_deleted=False,
        started_at__lt=now, store__platform__platform_type="tiktok",
    ).exclude(external_product_id="").select_related("store")
    return filter_queryset(actor, tasks, "influencers.outreach.manage").order_by(
        F("finalized_at").desc(nulls_first=True), "-pk")


def due_groups(tasks, saved, now):
    groups = defaultdict(list)
    recovery = set()
    for task in tasks:
        if task.external_product_id and due(task, saved, now):
            group = task.store_id, task.external_product_id
            groups[group].append(task)
            entry = saved.get(key(task), {})
            if (task.finalized_at or not (entry.get("report") or {}).get("complete")
                    or any(entry.get(k) != v for k, v in identity(task).items())):
                recovery.add(group)
    # Keep siblings in one daily request, even when only one needs recovery.
    return {group: groups[group] for group in sorted(groups, key=lambda g: g not in recovery)}


def refresh(actor, client, now, saved):
    groups = due_groups(active(actor, now), saved, now)
    if not client:
        return f"due_products={len(groups)}"
    for (store, product), tasks in groups.items():
        if client.exists(KEY + "cooldown"):
            return "cooldown"
        digest = hashlib.sha256(product.encode()).hexdigest()
        mark = f"{KEY}applications:{actor.tenant_id}:{store}:{digest}:{now.date()}"
        if not client.set(mark, "1", nx=True, ex=60):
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
            if run.status != "failed" or run.error_code != "APPLICATION_PAGE_PENDING":
                continue
            run.status = "running"
            run.started_at = now
            run.finished_at = None
            run.failed_count = 0
            run.error_code = ""
            run.masked_error_message = ""
            run.save()
        updated = []
        try:
            updated, count, complete, reason = refresh_product(actor, client, now, saved, store, product, tasks)
            run.masked_log = {**run.masked_log, "coverage_issue": reason,
                              "updated_tasks": [t.task_no for t in tasks if t.pk in updated],
                              "retained_tasks": [t.task_no for t in tasks if t.pk not in updated]}
            run.fetched_count = count
            run.updated_count = len(updated)
            run.skipped_count = len(tasks) - len(updated)
            run.status = "success" if complete else "failed"
            if not complete:
                run.failed_count = 1
                run.error_code = "APPLICATION_INCOMPLETE"
                run.masked_error_message = f"结果未完整，仅展示已核实下限：{reason}"
        except SlicePending:
            run.status = "failed"
            run.error_code = "APPLICATION_PAGE_PENDING"
            run.masked_error_message = "分页断点已保存，等待下一次执行"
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


def pending_snapshot(task, observations, now, complete):
    from apps.influencers.models import normalize_tiktok_username
    from apps.influencers.outreach_core import application_token

    people, handles, orders = set(), defaultdict(set), defaultdict(set)
    for who, username, order, status in observations:
        if not status or not who:
            complete = False
            continue
        if status == "PENDING":
            people.add(who)
        if username:
            handles[normalize_tiktok_username(username)].add(who)
        if order:
            orders[str(order)].add(who)

    def token(value):
        return application_token(task, "creator", value)

    def links(kind, pairs):
        # Only save keyed aliases that can prove an overlap, never usernames or orders.
        return {application_token(task, kind, value): sorted(map(token, ids))
                for value, ids in pairs.items() if not people.isdisjoint(ids)}

    return {"key": application_token(task, "version", 1), "people": sorted(map(token, people)),
            "handle": links("handle", handles), "order": links("order", orders),
            "end": str(now)[:19], "complete": complete}


def current_pending(task, fetch, observations, now, complete):
    snapshot = pending_snapshot(task, observations, now, complete)
    if snapshot["complete"] or not hasattr(fetch, "pending"):
        return snapshot
    # Incomplete history (including a resumed slice) cannot establish the current queue.
    pending = []
    try:
        _, verified, _ = collect(fetch.pending, task.external_product_id, now,
                                 observations=pending, budget_seconds=45)
    except (APIException, CommandError, ValueError, KeyError, TypeError, AttributeError):
        return snapshot
    if not verified or any(status != "PENDING" for _, _, _, status in pending):
        return snapshot
    # The pending response determines membership; use known orders only for identity.
    links = [(who, username, order, "LINK") for who, username, order, _ in observations if who and order]
    return pending_snapshot(task, pending + links, now, True)


def refresh_product(actor, client, now, saved, store, product, tasks):
    expected = {t.pk: identity(t) for t in tasks}
    deadlines = {t.pk: t.finalized_at for t in tasks}
    try:
        fetch = fetcher(actor, tasks[0], client)
        binding_data = [actor.tenant_id, store, product, str(now.date()), fetch.binding,
                        sorted((t.pk, identity(t)) for t in tasks)]
        binding = hmac.new(settings.SECRET_KEY.encode(), json.dumps(binding_data, sort_keys=True).encode(),
                           hashlib.sha256).hexdigest()
        checkpoint = PrivateCheckpoint(FILE.parent / ".outreach-checkpoints" / (binding + ".json"))
        observations = []
        rows, complete, reason = collect(fetch, product, now, checkpoint, binding, settings.SECRET_KEY,
                                         observations=observations)
    except (APIException, ValueError, KeyError, TypeError, AttributeError,
            MarketplaceStoreAuthorization.DoesNotExist,
            MarketplaceStoreAuthorization.MultipleObjectsReturned) as exc:
        raise CommandError(f"task={tasks[0].pk} retained prior report: {type(exc).__name__}") from None
    updated, retained = [], False
    pending = None
    if any(not t.finalized_at for t in tasks):
        pending = current_pending(tasks[0], fetch, observations, now, complete)
    for t in active(actor, now).filter(pk__in=expected):
        if t.store_id == store and identity(t) == expected[t.pk] and t.finalized_at == deadlines[t.pk]:
            result = aggregate(t, rows, now, complete)
            if not t.finalized_at:
                result["pending"] = pending
            prior = saved.get(key(t), {})
            # Do not compare different windows after reopening or correcting a completion date.
            previous = prior.get("report") or {}
            if (previous and all(prior.get(k) == v for k, v in expected[t.pk].items())
                    and previous.get("end", "") <= result["report"]["end"]
                    and previous.get("finalized") in (None, result["report"]["finalized"])):
                old = previous
                counts = daily_counts(result["report"]["lines"])
                if ((old.get("complete") and not complete)
                        or verified_count(result["report"]) < verified_count(old)
                        or any(counts.get(day, 0) < count for day, count in daily_counts(old["lines"]).items())):
                    # A protected report must not block a different task for this product.
                    retained = True
                    if not t.finalized_at and pending["complete"] and not previous.get("finalized"):
                        saved[key(t)] = {**prior, "pending": pending}
                        updated.append(t.pk)
                    continue
            saved[key(t)] = result
            updated.append(t.pk)
    if updated:
        publish(saved)
    if retained:
        return updated, len(rows), False, reason or "PRIOR_REPORT_RETAINED"
    return updated, len(rows), complete, reason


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
