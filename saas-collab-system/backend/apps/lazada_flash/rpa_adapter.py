"""Business half of the Lazada RPA contract."""
from datetime import datetime, timedelta
from importlib import import_module
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .lazada_preview import snapshot
from .models import LazadaFlashBatch as Batch, LazadaFlashStoreTask as Task, LazadaFlashDifference as Difference
from .plans import Unavailable, get_module_status, route

OPEN = {"deferred", "preparing", "waiting", "running", "manual_required"}
REVIEW = {"differences", "expired", "failed", "skipped"}


def service():
    try:
        api = import_module("apps.rpa.integration_v1")
    except ImportError:
        raise Unavailable() from None
    if not all(callable(getattr(api, name, None)) for name in ("submit", "cancel", "get_progress", "get_receipt")):
        raise Unavailable()
    return api


def context_for(batch):
    return dict(actor_id=batch.actor_id, tenant_id=batch.tenant_id, trace_id=uuid4().hex, identity="internal")


def request_for(task):
    action = "lazada_flash_live" if task.snapshot.get("live") else "lazada_flash_preview"
    return dict(schema_version=1, module="lazada_flash", action=action,
                business_type="lazada_flash_store_task", business_id=str(task.pk),
                batch_id=str(task.batch_id), display_no=f"FL-{task.batch_id}", store_id=str(task.store_id),
                snapshot_version=task.snapshot_version, snapshot=task.snapshot["wire"],
                dedupe_key=f"{action}:{task.pk}:{task.snapshot_version}",
                not_before=task.prepared_at.isoformat(), deadline=task.deadline.isoformat())


def authorize(*, context, business_id, phase, action="lazada_flash_preview"):
    from .tasks import Blocked, read_snapshot, resolve
    denied = dict(allowed=False, reason="FORBIDDEN")
    task = Task.objects.filter(pk=business_id, tenant_id=context["tenant_id"],
                               batch__actor_id=context["actor_id"]).first()
    live = bool(task and task.snapshot.get("live"))
    if not task or action != ("lazada_flash_live" if live else "lazada_flash_preview"):
        return denied
    phases = ("submit", "claim", "resume", "before_submit") if live else ("submit", "claim", "resume")
    if (phase not in phases or (task.cancel_requested and phase != "resume")
            or task.state not in ("waiting", "running") or not task.deadline or task.deadline <= timezone.now()
            or route(task.tenant_id, task.store_id) != "v1"
            or any(get_module_status(k) != "enabled" for k in ("marketing", "rpa"))):
        return denied
    if live and phase != "submit" and context.get("seller_ref") != task.snapshot["seller"]:
        return denied
    try:
        store, auth = resolve(task)
    except Exception:
        return denied
    # After submission the slot is expected to be occupied. Recheck live inventory
    # at the write boundary, never during receipt delivery or lease renewal.
    stale = timezone.now() - task.prepared_at >= timedelta(minutes=5)
    if phase == "before_submit" or (stale and not task.cancel_requested and not (live and phase == "resume")):
        try:
            wire, excluded, _ = read_snapshot(task, store, auth)
        except Blocked:
            raise service().IntegrationError("STALE_SNAPSHOT") from None
        except Exception:
            raise service().IntegrationError("ADAPTER_UNAVAILABLE", retryable=True) from None
        require(wire == task.snapshot["wire"] and excluded == task.snapshot["excluded"], "STALE_SNAPSHOT")
    reply = dict(allowed=True, reason="", snapshot_version=task.snapshot_version)
    if live:
        reply.update(store_id=str(task.store_id), snapshot=task.snapshot["wire"])
    return reply


def summary(tasks):
    states = [t.state for t in tasks]
    pending = sum(s in OPEN for s in states)
    if "manual_required" in states:
        status = "manual_required"
    elif pending:
        status = "preparing" if "preparing" in states else "running"
    elif len(set(states)) == 1:
        status = states[0]
    else:
        status = "exception"
    counts = {k: sum(t.counts.get(k, 0) for t in tasks)
              for k in ("total", "checked", "consistent", "difference_skus", "difference_rows")}
    return dict(status=status, stores=len(tasks), returned=sum(bool(t.receipt_id) for t in tasks),
                pending=pending, skipped=states.count("skipped"), passed=states.count("passed"), **counts)


def refresh(batch_id):
    batch = Batch.objects.select_for_update().get(pk=batch_id)
    tasks = list(batch.tasks.order_by("store_id", "ordinal"))
    previous = {}
    for task in tasks:
        prior = previous.get(task.store_id)
        if task.state == "deferred" and prior and prior.state not in OPEN:
            if prior.state == "passed" and not prior.cancel_requested:
                from .tasks import prepare
                task.state = "preparing"
                transaction.on_commit(lambda pk=task.pk: prepare.delay(pk), robust=True)
            else:
                task.state, task.reason = "skipped", "PREVIOUS_STOPPED"
            task.save(update_fields=["state","reason"])
        previous[task.store_id] = task
    batch.status = summary(tasks)["status"]
    if (batch.status not in OPEN and batch.notify_status == "none"
            and getattr(settings, "LAZADA_FLASH_SUMMARY_ENABLED", False)
            and any(t.snapshot.get("notify") for t in tasks)):
        from .tasks import send_summary
        batch.notify_status = "pending"
        transaction.on_commit(lambda: send_summary.delay(batch_id), robust=True)
    batch.save(update_fields=["status", "notify_status"])


def require(condition, code="INVALID_PAYLOAD"):
    if not condition:
        raise service().IntegrationError(code)


@transaction.atomic
def apply_result(*, context, result):
    task = Task.objects.select_for_update().filter(tenant_id=context["tenant_id"], pk=result["business_id"],
                                                  batch__actor_id=context["actor_id"]).first()
    require(task and task.rpa_task and str(result["task_id"]) == task.rpa_task, "FORBIDDEN")
    digest = snapshot(result)
    if task.result_digest:
        require(digest == task.result_digest, "RESULT_CONFLICT")
        return dict(receipt_id=task.receipt_id, business_state=task.state, replayed=True)
    require(not task.cancel_requested or result["status"] == "cancelled", "FORBIDDEN")
    require(task.state in OPEN and result["schema_version"] == 1 and
            result["snapshot_version"] == task.snapshot_version, "STALE_SNAPSHOT")
    rows = {r["sku_id"]: r for r in task.snapshot["wire"]["rows"]}
    status, checked, total = result["status"], result["checked"], result["total"]
    require(type(checked) is int and type(total) is int and 0 <= checked <= total == len(rows))
    require(type(result["attempt_no"]) is int and result["attempt_no"] > task.attempt_no)
    require(status in ("success", "failed", "manual_required", "cancelled"))
    require(status != "success" or checked == total)
    if task.snapshot.get("live"):
        require(result.get("action") == "lazada_flash_live")
        key = result.get("activity_id")
        require(isinstance(key, str) and (not key or key.isascii() and key.isdecimal()))
        if status == "success":
            require(key and result.get("verified") is True and total and not result["differences"])
        if key:
            task.snapshot["activity_id"] = key
    else:
        require(result.get("action", "lazada_flash_preview") == "lazada_flash_preview")
    seen = set()
    differences = []
    for item in result["differences"]:
        sku, field = item["sku_id"], item["field"]
        require(sku in rows and (sku, field) not in seen)
        seen.add((sku, field))
        expected, actual = item["expected"], item["actual"]
        if field == "missing":
            require(checked == total and expected is False and actual is True)
        else:
            require(field in ("price", "promotion", "available", "sku_quantity")
                    and expected == rows[sku][field] and type(expected) is type(actual) and expected != actual)
        differences.append(Difference(store_task=task, sku_id=sku, field=field, expected=expected, actual=actual))
    distinct = len({sku for sku, _ in seen})
    require(distinct <= checked)
    finished = datetime.fromisoformat(result["finished_at"].replace("Z", "+00:00"))
    require(timezone.is_aware(finished))
    Difference.objects.bulk_create(differences)
    task.counts = dict(total=total, checked=checked, consistent=checked-distinct,
                       difference_skus=distinct, difference_rows=len(seen))
    task.state = ("differences" if distinct else "passed") if status == "success" else status
    task.reason = result.get("error_code") or result.get("reason", "")
    if task.reason in ("DEADLINE_EXCEEDED", "STALE_SNAPSHOT"):
        task.state = "expired"
    task.step_code = result.get("last_success_step", "")
    task.finished_at = finished
    task.result_digest = digest
    task.receipt_id = uuid4().hex
    task.attempt_no = result["attempt_no"]
    task.save()
    refresh(task.batch_id)
    return dict(receipt_id=task.receipt_id, business_state=task.state, replayed=False)


def live_query(*, context, business_id, op, activity_id=""):
    from .plans import ZONE
    from .tasks import LazadaReadonlyClient, resolve, scheduled_activities
    task = Task.objects.filter(pk=business_id, tenant_id=context["tenant_id"],
                               batch__actor_id=context["actor_id"]).first()
    require(task and task.snapshot.get("live") and task.state in ("waiting", "running")
            and context.get("seller_ref") == task.snapshot["seller"] and task.rpa_task and op in ("lookup", "detail"), "FORBIDDEN")
    _, auth = resolve(task)
    client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
    start = datetime.fromisoformat(task.snapshot["wire"]["slot"]["start"]).astimezone(ZONE).replace(tzinfo=None)
    end = start + timedelta(hours=6)
    if op == "lookup":
        return {"hits": [dict(id=k, status=s) for a, b, s, k in scheduled_activities(client)
                         if a < end and b > start]}
    require(isinstance(activity_id, str) and activity_id.isdecimal())
    result = client._request("/rest/promotion/storeflashsale/get", {"id": activity_id})
    item = result["data"]
    require(str(result["success"]).lower() == "true" and str(item["id"]) == activity_id
            and item["period_start_time"] == str(start) and item["period_end_time"] == str(end))
    return {k: item[k] for k in ("id", "status", "period_start_time", "period_end_time", "sku_model_list")}
