from datetime import datetime, timezone as utc
from types import SimpleNamespace

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.readonly_clients import LazadaReadonlyClient
from .automation import FeishuConnection, FeishuMessageService, people
from .bindings import authorized
from .lazada_execution import edit_rows
from .lazada_preview import preview, snapshot
from .lazada_views import nearest_slots, overview, preview_slots, scheduled_activities
from .live import enabled
from .plans import Plan, ZONE, next_due, scoped, route, writable
from .rpa_adapter import Batch, Task, context_for, request_for, service, refresh


class Blocked(Exception):
    pass


def actor(record):
    return get_user_model().objects.get(tenant_id=record.tenant_id, pk=record.actor_id, is_active=True)


def resolve(task):
    writable()
    if route(task.tenant_id, task.store_id) != "v1":
        raise Blocked("ROUTE_CLOSED")
    store = scoped(actor(task.batch), [task.store_id], "execute")[task.store_id]
    from .models import LazadaRule
    if LazadaRule.objects.filter(tenant_id=task.tenant_id, store_id=task.store_id).exclude(run_state="enabled").exists():
        raise Blocked("STORE_DISABLED")
    if task.snapshot.get("live") and (not enabled() or not LazadaRule.objects.filter(
            tenant_id=task.tenant_id, store_id=task.store_id, run_state="enabled",
            version=task.snapshot["rule"]["version"]).exists()):
        raise Blocked("LIVE_CONFIG_CHANGED")
    auth = authorized(store)
    if (not auth or not auth.platform_store_id or str(auth.platform_store_id) != task.snapshot["seller"]
            or store.timezone != task.snapshot["timezone"]):
        raise Blocked("SCOPE_CHANGED")
    return store, auth


def read_snapshot(task, store, auth):
    client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
    rule = SimpleNamespace(**task.snapshot["rule"])
    hint = task.snapshot["hint"]
    now = timezone.now().astimezone(ZONE)
    local = now.replace(tzinfo=None)
    events = list(scheduled_activities(client))
    source = hint.get("source") or overview(client, rule, local, events)["source"]
    if not source:
        raise Blocked("NO_SOURCE")
    if getattr(task, "ordinal", 1) > 1:
        prior = Task.objects.get(batch_id=task.batch_id, store_id=task.store_id, ordinal=task.ordinal-1)
        if prior.state != "passed" or not prior.receipt_id:
            raise Blocked("PREVIOUS_STOPPED")
        previous = datetime.fromisoformat(prior.snapshot["wire"]["slot"]["start"]).astimezone(ZONE)
        after = max(local, previous.replace(tzinfo=None))
        slot = next((s for s in nearest_slots(after, rule.hours, events) if s.get("recommended")), None)
    elif hint.get("start"):
        day = datetime.fromisoformat(hint["start"]).date()
        slots = preview_slots(local, day, rule.hours, events)
        slot = next((s for s in slots if s["start"] == hint["start"] and s["action"] == "ready"), None)
    else:
        slot = next((s for s in nearest_slots(local, rule.hours, events) if s.get("recommended")), None)
    if slot and slot["action"] == "review":
        raise Blocked("PAUSED_ACTIVITY")
    if not slot or slot["action"] != "ready" or slot.get("activity_ids"):
        raise Blocked("NO_SLOT")
    start = datetime.fromisoformat(slot["start"]).replace(tzinfo=ZONE)
    if source == "catalog":
        if task.snapshot.get("live") or hint.get("source") != source:
            raise Blocked("NO_SOURCE")
        result = preview(client, source, rule, now, allow_catalog=True)
    else:
        result = preview(client, str(source), rule, now, require_finished=True)
    if hint.get("snapshot") and hint["snapshot"] != snapshot(result):
        raise Blocked("STALE_SNAPSHOT")
    rows = [dict(item_id=r["item_id"], sku_id=r["sku_id"], seller_sku=r["seller_sku"],
                 promotion=str(r["promotion"]), price=str(r["price"]), sku_quantity=r["quantity"],
                 available=r["available"]) for r in result["rows"] if not r["reason"]]
    if hint.get("selection"):
        rows = edit_rows(rows, hint["selection"])
        for row in rows:
            row.pop("limit", None)
    if len({r["sku_id"] for r in rows}) != len(rows) or len({(r["item_id"], r["seller_sku"]) for r in rows}) != len(rows):
        raise Blocked("AMBIGUOUS_SKU")
    wire = dict(source=str(source), slot=dict(start=start.isoformat(), action="ready", activity_ids=[]), rows=rows)
    return wire, [r for r in result["rows"] if r["reason"]], start.astimezone(utc.utc)


def station_ready(task):
    # Advisory only. RPA still owns assignment and rechecks eligibility at claim.
    from apps.rpa import dispatch
    from apps.rpa.models import RPAAccountLock, RPAAction, RPAStoreBinding, RPATask

    api = service()
    action = RPAAction.objects.select_related("module").filter(
        module__tenant_id=task.tenant_id, module__code=api.MODULE, code="lazada_flash_live" if task.snapshot.get("live") else api.ACTION).first()
    if not action or not api.opened(action):
        raise Blocked("MODULE_PAUSED")
    probe = SimpleNamespace(tenant_id=task.tenant_id, store_id=str(task.store_id), action=action,
                            task_type=action.code, payload={"action": action.code},
                            execution_mode="production" if task.snapshot.get("live") else "dry_run")
    if RPATask.objects.filter(tenant_id=task.tenant_id, action=action, store_id=probe.store_id,
                              status__in=("pending", "retrying")).exists():
        return False
    if RPAAccountLock.objects.filter(tenant_id=task.tenant_id, platform="lazada",
                                     account_alias=dispatch.digest(task.snapshot["seller"]),
                                     lock_status=RPAAccountLock.LockStatus.HELD).exists():
        return False
    policy = dispatch.policy(probe)
    bindings = RPAStoreBinding.objects.select_related("agent").filter(
        agent__tenant_id=task.tenant_id, store_id=probe.store_id, platform="lazada",
        status="verified", takeover=True, seller_ref=task.snapshot["seller"])
    if policy and policy.mode not in ("auto", "preferred"):
        bindings = bindings.filter(agent_id=policy.target_agent_id)
    now = timezone.now()
    return any(dispatch.eligible(b.agent, probe, now) for b in bindings)


def wait_for_station(task):
    if station_ready(task):
        return False
    Task.objects.filter(pk=task.pk, state="preparing", rpa_task=None,
                        cancel_requested=False).exclude(reason="NO_CAPACITY").update(reason="NO_CAPACITY")
    return True


@shared_task
def prepare(task_id):
    task = Task.objects.get(pk=task_id)
    if task.rpa_task or task.cancel_requested or task.state not in ("preparing", "waiting"):
        return
    if task.state == "preparing":
        reason, state = "", "waiting"
        try:
            if task.snapshot["hint"].get("skip"):
                raise Blocked("PREVIEW_UNAVAILABLE")
            try:
                store, auth = resolve(task)
            except (APIException, get_user_model().DoesNotExist) as exc:
                raise Blocked("SCOPE_CHANGED") from exc
            if wait_for_station(task):
                return
            wire, excluded, deadline = read_snapshot(task, store, auth)
            if wire["rows"] and wait_for_station(task):
                return
            if not wire["rows"]:
                state, reason = "skipped", "NO_SKU"
        except Blocked as exc:
            reason = str(exc)
            state = "expired" if reason == "STALE_SNAPSHOT" else "skipped"
        except TimeoutError:
            state, reason = "failed", "READ_TIMEOUT"
        except Exception:
            state, reason = "failed", "READ_FAILED"
        with transaction.atomic():
            task = Task.objects.select_for_update().get(pk=task_id)
            if task.state != "preparing":
                return
            if not reason or reason == "NO_SKU":
                task.snapshot.update(wire=wire, excluded=excluded)
                task.counts = dict(total=len(wire["rows"]))
                task.deadline = deadline
                task.prepared_at = timezone.now()
            task.state, task.reason = state, reason
            task.save()
            refresh(task.batch_id)
        if reason:
            return
    # Submit and persist the logical ID atomically with the in-process service.
    with transaction.atomic():
        task = Task.objects.select_for_update().get(pk=task_id)
        if task.rpa_task or task.state != "waiting" or task.cancel_requested:
            return
        if task.deadline <= timezone.now():
            task.state, task.reason = "expired", "STALE_SNAPSHOT"
        else:
            try:
                with transaction.atomic():
                    submit = service().create_live_task if task.snapshot.get("live") else service().submit
                    reply = submit(context=context_for(task.batch), request=request_for(task))
                    task.rpa_task = str(reply["task_id"])
                    task.reason = ""
            except Exception as exc:
                task.reason = getattr(exc, "code", "ADAPTER_UNAVAILABLE")
                if task.reason in ("FORBIDDEN", "INVALID_PAYLOAD", "STALE_SNAPSHOT", "SCOPE_CHANGED"):
                    task.state = "expired" if task.reason == "STALE_SNAPSHOT" else "failed"
        task.save()
        refresh(task.batch_id)


def reconcile(batch):
    # Unclaimed expirations and lease loss may have no worker result callback.
    active = batch.tasks.filter(state__in=["waiting", "running", "manual_required"],
                                rpa_task__isnull=False, receipt_id="")
    ids = list(active.values_list("rpa_task", flat=True))
    if not ids:
        return
    try:
        progress = service().get_progress(context=context_for(batch), task_ids=ids)
    except Exception:
        return
    for item in progress:
        state = {"claimed": "running", "running": "running", "retrying": "waiting", "pending": "waiting",
                 "manual_required": "manual_required", "cancelled": "cancelled"}.get(item["status"])
        if not state:
            continue
        reason = item.get("wait_reason") or ""
        if reason == "DEADLINE_EXCEEDED" and state == "cancelled":
            state = "expired"
        with transaction.atomic():
            if reason == "STALE_SNAPSHOT" and item["status"] in ("pending", "retrying"):
                try:
                    reply = service().cancel(context=context_for(batch), task_id=item["task_id"],
                                             request_id=f"expired-{item['task_id']}", reason=reason)
                except Exception:
                    continue
                if reply["status"] != "cancelled":
                    continue
                state = "expired"
            task = active.select_for_update().filter(rpa_task=item["task_id"]).first()
            if task and (task.state, task.reason) != (state, reason):
                task.state, task.reason = state, reason
                task.save(update_fields=["state", "reason"])
                refresh(batch.pk)


@shared_task
def scan():
    from .batches import create_batch
    now = timezone.now()
    if getattr(settings, "LAZADA_FLASH_SUMMARY_ENABLED", False):
        for batch_id in Batch.objects.filter(notify_status="pending").values_list("pk", flat=True):
            send_summary.delay(batch_id)
    for pk in Task.objects.filter(state__in=["preparing", "waiting"], rpa_task=None).values_list("pk", flat=True):
        prepare.delay(pk)
    active = Task.objects.filter(state__in=["waiting", "running", "manual_required"],
                                 rpa_task__isnull=False, receipt_id="")
    for batch in Batch.objects.filter(pk__in=active.values("batch_id")):
        reconcile(batch)
    for pk in Plan.objects.filter(enabled=True, next_due_at__lte=now).values_list("pk", flat=True):
        try:
            with transaction.atomic():
                plan = Plan.objects.select_for_update().get(pk=pk)
                due = plan.next_due_at
                if not plan.enabled or not due or due > now:
                    continue
                user = get_user_model().objects.get(pk=plan.owner_id, tenant_id=plan.tenant_id, is_active=True)
                key = f"schedule:{plan.tenant_id}:{pk}:{int(due.timestamp())}"
                create_batch(user, dict(request_id=key, plan_id=pk, version=plan.version), due)
                plan.last_tick = due.astimezone(ZONE).strftime("%Y-%m-%d %H:%M")
                plan.next_due_at = next_due(plan.schedule, now)
                plan.save(update_fields=["last_tick", "next_due_at"])
        except (APIException, get_user_model().DoesNotExist):
            continue


@shared_task
def send_summary(batch_id):
    if not getattr(settings, "LAZADA_FLASH_SUMMARY_ENABLED", False):
        return
    with transaction.atomic():
        batch = Batch.objects.select_for_update().get(pk=batch_id)
        if batch.notify_status not in ("pending", "failed"):
            return
        writable()
        ids = {i for task in batch.tasks.all() for i in task.snapshot["notify"]}
        try:
            conn = FeishuConnection.objects.get(tenant_id=batch.tenant_id, enabled=True)
            users = list(people(batch.tenant_id).filter(user_id__in=ids))
            if len(users) != len(ids):
                raise ValueError
            for user in users:
                FeishuMessageService().send(conn, user.open_id, "text",
                    {"text": f"Lazada 闪购{'正式运行' if batch.snapshot.get('live') else '预览'} FL-{batch.pk} 已完成，请登录查看授权范围内的结果。"},
                    f"lz-preview:{batch.pk}:summary:{user.user_id}")
            batch.notify_status = "sent"
        except Exception:
            batch.notify_status = "failed"
        batch.save(update_fields=["notify_status"])
