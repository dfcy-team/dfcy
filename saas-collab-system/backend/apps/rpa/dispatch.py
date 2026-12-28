import hashlib
import json
import re
import uuid
from datetime import timedelta, timezone as tz
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from . import integration_v1 as api
from .integration_v1 import IntegrationError, require
from .device_services import source_current
from .models import (RPAAction, RPAAgent, RPAAgentGrant, RPADispatchPolicy, RPAStoreBinding,
                     RPATask, RPATaskAttempt, RPATaskStepLog)
from .stability_services import acquire_account_lock, AccountLockConflict, refresh_account_lock, release_account_lock

LEASE = timedelta(seconds=180)
ACTIVE = ("claimed", "running", "manual_required")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def version(s):
    return tuple(map(int, s.split("."))) if re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,5}){2}", s) else ()


def eligible(agent, task, now, running=False):
    if not agent or agent.tenant_id != task.tenant_id or agent.status != "active" or agent.revoked_at:
        return None
    if agent.execution_mode != "production" or not agent.identity_version or not agent.device_digest:
        return None
    if not running and (not agent.capacity or not agent.last_heartbeat_at or agent.last_heartbeat_at <= now - LEASE or
            RPATask.objects.filter(claimed_by=agent, status__in=ACTIVE).exists()):
        return None
    if task.task_type != task.action.code or task.payload.get("action") != task.task_type:
        return None
    if task.execution_mode != ("production" if task.task_type == api.LIVE else "dry_run"):
        return None
    if task.task_type == api.LIVE and version(agent.client_version) < (2, 1, 0):
        return None
    if task.task_type not in (agent.capabilities or []) or version(agent.client_version) < version(task.action.min_version):
        return None
    grant = RPAAgentGrant.objects.filter(agent=agent, action=task.action, enabled=True).first()
    binding = RPAStoreBinding.objects.filter(agent=agent, store_id=task.store_id, status="verified",
        verified_at__isnull=False, takeover=True, platform="lazada").first()
    if grant and binding and binding.environment_ref and binding.seller_ref and source_current(binding):
        return dict(identity=agent.identity_version, binding=binding.version, grant=grant.version,
                    seller=binding.seller_ref, environment=binding.environment_ref)


def policy(task):
    qs = RPADispatchPolicy.objects.filter(action=task.action)
    return qs.filter(scope_key="store/"+task.store_id).first() or qs.filter(scope_key="default").first()


def response(a):
    return dict(task_id=str(a.task_id), attempt_id=str(a.pk), attempt_no=a.attempt_no,
        generation=str(a.generation), lease_until=a.lease_until.isoformat(), action=a.task.task_type,
        request=a.task.payload, environment_ref=a.versions["environment"], seller_ref=a.versions["seller"])


def wait(t, code):
    t.wait_reason = code
    t.save(update_fields=["wait_reason", "status", "finished_at", "updated_at"])


@transaction.atomic
def claim(*, agent, request_id):
    require(api.ident(request_id))
    actions = {action.pk: action for action in RPAAction.objects.select_for_update().select_related("module").filter(
        module__tenant_id=agent.tenant_id, module__code=api.MODULE, code__in=[api.ACTION, api.LIVE]).order_by("pk")}
    if not actions:
        return None
    current = RPAAgent.objects.select_for_update().get(pk=agent.pk, tenant_id=agent.tenant_id)
    require(current.identity_version == agent.identity_version, "FORBIDDEN")
    now = timezone.now()
    old = RPATaskAttempt.objects.filter(agent=current, claim_id=request_id).first()
    if old:
        require(old.task.task_type != api.LIVE or not old.last_success_step, "LEASE_LOST")
        checked = eligible(current, old.task, now, True)
        require(checked and all(old.versions[k] == value for k,value in checked.items())
                and old.task.deadline > now, "LEASE_LOST")
        require(old.status == "running" and old.lease_until > now and not old.task.cancel_requested
                and api.opened(old.task.action) and eligible(current, old.task, now, True)
                and old.versions["identity"] == current.identity_version, "LEASE_LOST")
        api.authorize(dict(old.task.origin, seller_ref=checked["seller"]), old.task.payload, "claim")
        return response(old)
    qs = RPATask.objects.select_for_update().filter(tenant_id=current.tenant_id, protocol_version=2,
        action_id__in=actions.keys(), business_type=api.BUSINESS,
        status__in=("pending", "retrying"), not_before__lte=now).order_by("-priority", "deadline", "created_at", "pk")
    for t in qs:
        action = actions[t.action_id]
        t.action = action
        if action.code not in (current.capabilities or []):
            continue
        if action.code == api.LIVE and (t.status != "pending" or t.attempts.exists()):
            continue
        if not RPAAgentGrant.objects.filter(agent=current, action=action, enabled=True).exists():
            continue
        if t.deadline <= now:
            t.status, t.finished_at = "cancelled", now
            wait(t, "DEADLINE_EXCEEDED")
            continue
        if not api.opened(action):
            wait(t, "MODULE_PAUSED")
            continue
        p = policy(t)
        if p and p.mode != "auto" and p.target_agent_id != current.pk and (
                p.mode != "preferred" or eligible(p.target_agent, t, now)):
            wait(t, "WAIT_TARGET")
            continue
        v = eligible(current, t, now)
        if not v:
            wait(t, "NO_CAPACITY" if eligible(current, t, now, True) else "NO_BINDING")
            continue
        try:
            api.authorize(dict(t.origin, seller_ref=v["seller"]), t.payload, "claim")
        except IntegrationError as exc:
            wait(t, exc.code)
            continue
        v.update(policy=p.version if p else 0, action=action.version, module=action.module.version,
                 fallback=bool(p and p.mode == "preferred" and p.target_agent_id != current.pk))
        # Use only a stable pseudonymous seller key in the shared lock table.
        original = t.payload
        t.payload = dict(platform="lazada", account_alias=digest(v["seller"]))
        try:
            acquire_account_lock(t, now, 180)
        except AccountLockConflict:
            wait(t, "ACCOUNT_LOCKED")
            continue
        finally:
            t.payload = original
        t.status, t.claimed_by, t.claimed_at, t.started_at = "running", current, now, now
        t.wait_reason = ""
        t.save()
        a = RPATaskAttempt.objects.create(tenant_id=t.tenant_id, task=t, agent=current, claim_id=request_id,
            attempt_no=t.attempts.count()+1, generation=uuid.uuid4(), versions=v, status="running",
            started_at=now, heartbeat_at=now, lease_until=now+LEASE)
        return response(a)
    return None


def isolate(t, a, reason):
    t.status, t.wait_reason = "manual_required", reason
    a.status, a.manual_required, a.masked_error = t.status, True, reason
    t.save()
    a.save()


def locked(agent, attempt_id, generation):
    current = RPAAgent.objects.select_for_update().get(pk=agent.pk, tenant_id=agent.tenant_id)
    qs = RPATaskAttempt.objects.filter(pk=attempt_id, tenant_id=current.tenant_id, agent=current)
    t = RPATask.objects.select_for_update().filter(pk=qs.values("task_id")[:1], protocol_version=2,
                                                 tenant_id=current.tenant_id).first()
    require(t, "FORBIDDEN")
    a = qs.select_for_update().get()
    require(str(a.generation) == generation and current.identity_version == agent.identity_version
            == a.versions["identity"] and not current.revoked_at, "LEASE_LOST")
    return t, a, current


def live(t, a, current, now):
    require(a.status == t.status == "running" and t.claimed_by_id == current.pk, "LEASE_LOST")
    reason = ""
    if a.lease_until <= now:
        reason = "LEASE_LOST"
    elif t.deadline <= now:
        reason = "DEADLINE_EXCEEDED"
    elif not api.opened(t.action):
        reason = "MODULE_PAUSED"
    else:
        v = eligible(current, t, now, True)
        if t.task_type == api.LIVE:
            rule = policy(t)
            if (a.versions["action"] != t.action.version or a.versions["module"] != t.action.module.version
                    or a.versions["policy"] != (rule.version if rule else 0)):
                v = None
        if not v or any(a.versions[k] != val for k, val in v.items()):
            reason = "SCOPE_CHANGED"
        else:
            try:
                api.authorize(dict(t.origin, seller_ref=v["seller"]), t.payload, "resume")
            except IntegrationError as exc:
                reason = exc.code
    if reason:
        isolate(t, a, reason)
    return reason


@transaction.atomic
def heartbeat(*, agent, attempt_id, generation, event=None):
    t, a, current = locked(agent, attempt_id, generation)
    now = timezone.now()
    reason = live(t, a, current, now)
    if t.cancel_requested and not reason:
        isolate(t, a, "RESULT_UNKNOWN")
        reason = "CANCELLED"
    if reason:
        return dict(proceed=False, reason=reason)
    last = t.step_logs.filter(attempt=a).order_by("-seq").first()
    seq = last.seq if last else 0
    if event is not None:
        api.exact(event, "task_id attempt_no seq step_code status occurred_at checked total")
        api.stamp(event["occurred_at"])
        require(event["task_id"] == str(t.pk) and event["attempt_no"] == a.attempt_no
                and api.quantity(event["seq"]) and event["seq"] > 0 and event["status"] in ("running","success","failed")
                and api.quantity(event["total"]) and api.quantity(event["attempt_no"])
                and api.quantity(event["checked"]) and event["checked"] <= event["total"]
                and event["total"] == len(t.payload["snapshot"]["rows"]))
        if t.task_type == api.LIVE:
            require(event["status"] == "success" and event["seq"] <= seq + 1)
        if event["seq"] <= seq:
            require(t.step_logs.get(attempt=a, seq=event["seq"]).progress == event, "DUPLICATE_CONFLICT")
            if event["step_code"] == "BEFORE_SUBMIT":
                return dict(proceed=True, ack=seq, replayed=True, lease_until=a.lease_until.isoformat())
        elif event["seq"] == seq+1:
            steps = api.LIVE_STEPS if t.task_type == api.LIVE else api.STEPS
            index = steps.index(a.last_success_step)+1 if a.last_success_step else 0
            require(index < len(steps) and steps[index] == event["step_code"])
            if event["step_code"] == "VERIFY_ACTIVITY":
                require(a.versions.get("verified_id"), "RESULT_UNKNOWN")
            if event["step_code"] == "BEFORE_SUBMIT":
                require(a.versions.get("empty_slot"), "STALE_SNAPSHOT")
                require(event["status"] == "success" and event["checked"] == event["total"])
                api.authorize(dict(t.origin, seller_ref=a.versions["seller"]), t.payload, "before_submit")
            seq += 1
            RPATaskStepLog.objects.create(tenant_id=t.tenant_id, task=t, attempt=a, seq=seq,
                step_name=event["step_code"], status=event["status"], progress=event)
            if event["status"] == "success":
                a.last_success_step = event["step_code"]
    if a.last_success_step == "REPORT":
        t.delivery_state = "pending"
        t.save(update_fields=["delivery_state", "updated_at"])
    a.heartbeat_at, a.lease_until = now, now+LEASE
    a.save()
    refresh_account_lock(t, now, 180)
    return dict(proceed=True, ack=seq, lease_until=a.lease_until.isoformat())


def validate_result(t, a, r):
    keys = "schema_version task_id business_id snapshot_version attempt_no status checked total differences finished_at"
    if isinstance(r, dict) and r.get("status") in ("failed", "manual_required"):
        keys += " error_code last_success_step"
    if t.task_type == api.LIVE:
        keys += " action activity_id verified"
    api.exact(r, keys)
    if t.task_type == api.LIVE:
        require(r["action"] == api.LIVE and type(r["verified"]) is bool and isinstance(r["activity_id"], str))
        if r["status"] == "success":
            require(r["verified"] and a.versions.get("verified_id") == r["activity_id"] and re.fullmatch("[1-9][0-9]{0,23}", r["activity_id"]) and not r["differences"])
        else:
            require(not r["verified"] and r["activity_id"] == "")
            if a.last_success_step in ("BEFORE_SUBMIT", "VERIFY_ACTIVITY", "REPORT"):
                require(r["status"] == "manual_required" and r["error_code"] == "RESULT_UNKNOWN")
    api.stamp(r["finished_at"])
    rows = {x["sku_id"]: x for x in t.payload["snapshot"]["rows"]}
    require(all(api.quantity(r[k]) for k in ("schema_version","snapshot_version","attempt_no","total")))
    require(r["task_id"] == str(t.pk) and r["business_id"] == t.business_id
            and r["schema_version"] == 1 and r["snapshot_version"] == t.payload["snapshot_version"]
            and r["attempt_no"] == a.attempt_no and type(r["differences"]) is list
            and api.quantity(r["checked"]) and r["total"] == len(rows) and r["checked"] <= len(rows))
    if r["status"] == "success":
        require(r["checked"] == len(rows) and a.last_success_step == "REPORT" and not t.cancel_requested)
    elif r["status"] == "cancelled":
        require(t.cancel_requested)
    else:
        require(r["status"] in ("failed", "manual_required") and r["last_success_step"] == a.last_success_step
                and r["error_code"] in ("LOGIN_REQUIRED","PAGE_CHANGED","STALE_SNAPSHOT","SCOPE_CHANGED","RESULT_UNKNOWN"))
    seen = set()
    for d in r["differences"]:
        api.exact(d, "sku_id field expected actual")
        sku, field = d["sku_id"], d["field"]
        require(api.ident(sku) and sku in rows and field in ("promotion","price","sku_quantity","available","missing"))
        require((sku, field) not in seen)
        seen.add((sku, field))
        if field == "missing":
            require(d["expected"] is False and d["actual"] is True and r["checked"] == len(rows))
        else:
            check = api.money if field in ("promotion","price") else api.quantity
            require(check(d["actual"]) and check(d["expected"]) and d["expected"] == rows[sku][field]
                    and d["actual"] != d["expected"])
    require(len({s for s, _ in seen}) <= r["checked"])


@transaction.atomic
def finish(*, agent, attempt_id, generation, result):
    t, a, current = locked(agent, attempt_id, generation)
    fingerprint = digest(result)
    if a.receipt_id:
        if a.result_digest != fingerprint:
            a.conflict = True
            a.save(update_fields=["conflict"])
            return {"error": "RESULT_CONFLICT"}
        return dict(receipt_id=a.receipt_id, replayed=True)
    now = timezone.now()
    reason = live(t, a, current, now)
    if reason:
        return {"error": reason}
    validate_result(t, a, result)
    try:
        receipt = api.adapter().apply_result(context=t.origin, result=result)
    except IntegrationError:
        raise
    except Exception:
        raise IntegrationError("DELIVERY_PENDING", t.origin["trace_id"], True) from None
    require(receipt and receipt.get("receipt_id"), "DELIVERY_PENDING")
    a.result_digest, a.receipt_id, a.received_at = fingerprint, str(receipt["receipt_id"]), now
    a.status = t.status = result["status"]
    t.delivery_state = "delivered"
    t.result = dict(checked=result["checked"], receipt_id=a.receipt_id,
                    differences=len({d["sku_id"] for d in result["differences"]}))
    if t.task_type == api.LIVE:
        t.result.update(activity_id=result["activity_id"], verified=result["verified"])
    if t.status == "manual_required":
        isolate(t, a, result["error_code"])
    else:
        t.finished_at = a.finished_at = now
        release_account_lock(t, now)
    t.save()
    a.save()
    return dict(receipt_id=a.receipt_id, replayed=False)


@transaction.atomic
def expire():
    now = timezone.now()
    for t in RPATask.objects.select_for_update().filter(protocol_version=2, status="running"):
        a = t.attempts.select_for_update().get(status="running")
        if a.lease_until <= now:
            isolate(t, a, "LEASE_LOST")
    return RPATask.objects.filter(protocol_version=2, status__in=("pending","retrying"),
                                  deadline__lte=now).update(status="cancelled", wait_reason="DEADLINE_EXCEEDED", finished_at=now)

@transaction.atomic
def live_query(*, agent, attempt_id, generation, op, activity_id):
    t, a, current = locked(agent, attempt_id, generation)
    require(t.task_type == api.LIVE and not t.cancel_requested, "FORBIDDEN")
    reason = live(t, a, current, timezone.now())
    if reason:
        return {"error": reason}
    require(op in ("lookup", "detail") and isinstance(activity_id, str))
    if op == "detail":
        require(a.last_success_step == "BEFORE_SUBMIT" and a.versions.get("candidate") == activity_id and re.fullmatch("[1-9][0-9]{0,23}", activity_id))
    else:
        require(activity_id == "" and a.last_success_step in ("CHECK_STOCK", "BEFORE_SUBMIT"))
    try:
        data = api.adapter().live_query(context=dict(t.origin, seller_ref=a.versions["seller"]),
            business_id=t.business_id, op=op, activity_id=activity_id)
    except api.IntegrationError:
        raise
    except Exception:
        raise api.IntegrationError("ADAPTER_UNAVAILABLE") from None
    require(isinstance(data, dict))
    if op == "lookup":
        require(isinstance(data.get("hits"), list))
        hits = data["hits"]
        if a.last_success_step == "CHECK_STOCK":
            a.versions["empty_slot"] = not hits
        else:
            a.versions.pop("candidate", None)
            a.versions.pop("verified_id", None)
            if len(hits) == 1 and hits[0].get("status") == "NOT_START":
                a.versions["candidate"] = str(hits[0]["id"])
        data = {"hits": [{"id": str(h["id"]), "status": h["status"]} for h in hits]}
    else:
        require(str(data.get("id")) == activity_id)
        verify_activity(t.payload["snapshot"], data)
        a.versions["verified_id"] = activity_id
        data = {k: data[k] for k in ("id", "status", "period_start_time", "period_end_time", "sku_model_list")}
        data["sku_model_list"] = [{k: row[k] for k in ("item_id", "sku_id", "price", "sku_quantity")}
                                  for row in data["sku_model_list"]]
    a.save(update_fields=["versions"])
    return data


def verify_activity(snapshot, detail):
    start = api.stamp(snapshot["slot"]["start"]).astimezone(tz(timedelta(hours=8))).replace(tzinfo=None)
    require(detail.get("status") == "NOT_START" and detail.get("period_start_time") == str(start)
            and detail.get("period_end_time") == str(start + timedelta(hours=6)), "RESULT_UNKNOWN")

    def contents(rows):
        return {(str(row["item_id"]), str(row["sku_id"])): (Decimal(str(row["price"])),
                Decimal(str(row["sku_quantity"]))) for row in rows}

    try:
        actual = detail["sku_model_list"]
        require(isinstance(actual, list) and len(actual) == len(snapshot["rows"])
                and contents(actual) == contents(snapshot["rows"]), "RESULT_UNKNOWN")
    except (KeyError, TypeError, InvalidOperation):
        raise IntegrationError("RESULT_UNKNOWN") from None
