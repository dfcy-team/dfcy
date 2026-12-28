"""In-process contract. Context is constructed by trusted backend code only."""
import re
from datetime import datetime, timezone as tz
from decimal import Decimal
from importlib import import_module

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.common.module_gate import get_module_status
from .models import RPAAction, RPATask

ACTION = "lazada_flash_preview"
LIVE = "lazada_flash_live"
MODULE = "lazada_flash"
BUSINESS = "lazada_flash_store_task"
STEPS = "CLAIM OPEN_ENV VERIFY_SELLER LOCATE_SOURCE CHECK_SLOT CHECK_ITEMS CHECK_STOCK REPORT".split()


LIVE_STEPS = STEPS[:-1] + ["BEFORE_SUBMIT", "VERIFY_ACTIVITY", "REPORT"]


class IntegrationError(Exception):
    def __init__(self, code, trace_id="", retryable=False):
        super().__init__(code)
        self.code, self.trace_id, self.retryable = code, trace_id, retryable


def require(condition, code="INVALID_PAYLOAD"):
    if not condition:
        raise IntegrationError(code)


def adapter():
    try:
        return import_module("apps.lazada_flash.rpa_adapter")
    except ImportError:
        raise IntegrationError("ADAPTER_UNAVAILABLE", retryable=True) from None


def authorize(context, request, phase):
    try:
        extra = {"action": LIVE} if request["action"] == LIVE else {}
        decision = adapter().authorize(context=context, business_id=request["business_id"], phase=phase, **extra)
    except IntegrationError:
        raise
    except Exception:
        raise IntegrationError("ADAPTER_UNAVAILABLE", context["trace_id"], True) from None
    require(isinstance(decision, dict) and decision.get("allowed") is True, "FORBIDDEN")
    require(decision.get("snapshot_version") == request["snapshot_version"], "STALE_SNAPSHOT")
    if request["action"] == LIVE:
        require(str(decision.get("store_id")) == request["store_id"], "SCOPE_CHANGED")
        require(decision.get("snapshot") == request["snapshot"], "STALE_SNAPSHOT")


def exact(data, keys):
    require(type(data) is dict and set(data) == set(keys.split()))


def stamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(dt.tzinfo is not None and "T" in value)
        return dt.astimezone(tz.utc)
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise IntegrationError("INVALID_PAYLOAD") from None


def ident(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)


def quantity(value):
    return type(value) is int and 0 <= value <= 2147483647


def money(value):
    return type(value) is str and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value)


def validate(r, code=ACTION):
    exact(r, "schema_version module action business_type business_id batch_id display_no store_id "
             "snapshot_version dedupe_key not_before deadline snapshot")
    require(type(r["schema_version"]) is int and r["schema_version"] == 1, "UNSUPPORTED_VERSION")
    require((r["module"], r["action"], r["business_type"]) == (MODULE, code, BUSINESS))
    require(all(ident(r[k]) for k in ("business_id", "batch_id", "store_id", "display_no")))
    require(quantity(r["snapshot_version"]) and r["snapshot_version"] > 0)
    require(r["dedupe_key"] == f"{code}:{r['business_id']}:{r['snapshot_version']}")
    require(stamp(r["not_before"]) < stamp(r["deadline"]))
    snap = r["snapshot"]
    exact(snap, "source slot rows")
    exact(snap["slot"], "start action activity_ids")
    start = stamp(snap["slot"]["start"])
    if code == LIVE:
        require(stamp(r["deadline"]) <= start and start.minute == start.second == start.microsecond == 0)
        require((start.hour + 8) % 6 == 0 and isinstance(snap["source"], str)
                and re.fullmatch("[0-9]{1,24}", snap["source"]))
    require(ident(snap["source"]) and snap["slot"]["action"] == "ready" and snap["slot"]["activity_ids"] == [])
    rows = snap["rows"]
    require(type(rows) is list and rows)
    for row in rows:
        exact(row, "item_id sku_id seller_sku promotion price sku_quantity available")
        require(ident(row["sku_id"]) and ident(row["item_id"]))
        require(type(row["seller_sku"]) is str and 0 < len(row["seller_sku"].strip()) <= 150)
        require(money(row["price"]) and money(row["promotion"]))
        if code == LIVE:
            require(0 < Decimal(row["price"]) <= Decimal(row["promotion"]))
        require(quantity(row["available"]) and quantity(row["sku_quantity"])
                and 0 < row["sku_quantity"] <= row["available"])
    require(len({row["sku_id"] for row in rows}) == len(rows))
    require(len({(row["item_id"], row["seller_sku"]) for row in rows}) == len(rows))


def scope(context):
    require(isinstance(context, dict) and all(context.get(k) for k in ("actor_id", "tenant_id", "trace_id")), "FORBIDDEN")
    return RPATask.objects.filter(tenant_id=context["tenant_id"], protocol_version=2,
                                  origin__actor_id=context["actor_id"], business_type=BUSINESS)


def opened(action):
    return (get_module_status("rpa") == get_module_status("marketing") == "enabled"
            and action.enabled and action.module.enabled and action.schema_version == 1
            and action.module.code == MODULE and (action.code == ACTION or
                (action.code == LIVE and getattr(settings, "RPA_LAZADA_FLASH_LIVE_ENABLED", False) is True)))


def submit(*, context, request):
    return _submit(context, request, ACTION)


def create_live_task(*, context, request):
    return _submit(context, request, LIVE)


@transaction.atomic
def _submit(context, request, code):
    qs = scope(context)
    try:
        validate(request, code)
        authorize(context, request, "submit")
        action = RPAAction.objects.select_for_update().select_related("module").filter(
            module__tenant_id=context["tenant_id"], module__code=MODULE, code=code).first()
        require(action, "MODULE_PAUSED")
        task = qs.filter(dedupe_key=request["dedupe_key"]).first()
        replay = bool(task)
        if task:
            require(task.payload == request, "DUPLICATE_CONFLICT")
        else:
            require(opened(action), "MODULE_PAUSED")
            require(stamp(request["deadline"]) > timezone.now(), "DEADLINE_EXCEEDED")
            require(not RPATask.objects.filter(tenant_id=context["tenant_id"],
                    dedupe_key=request["dedupe_key"]).exists(), "DUPLICATE_CONFLICT")
            task = RPATask.objects.create(tenant_id=context["tenant_id"], action=action, protocol_version=2,
                business_type=BUSINESS, business_id=request["business_id"], task_type=code,
                store_id=request["store_id"], dedupe_key=request["dedupe_key"], payload=request,
                origin={k: context[k] for k in ("actor_id", "tenant_id", "trace_id", "identity") if k in context},
                not_before=stamp(request["not_before"]), deadline=stamp(request["deadline"]),
                max_retry_count=0, execution_mode="production" if code == LIVE else "dry_run")
        return dict(task_id=str(task.pk), status=task.status, dedupe_key=task.dedupe_key, replayed=replay)
    except IntegrationError as exc:
        exc.trace_id = context["trace_id"]
        raise


def visible_preview_ids(user, task_ids):
    from apps.permissions.services import check_user_permission
    from .internal_scope import filter_rpa_tasks

    code = "rpa.tasks.view"
    if get_module_status("rpa") not in ("enabled", "pilot_readonly") or not check_user_permission(user, code):
        return set()
    query = RPATask.objects.filter(tenant_id=user.tenant_id, pk__in=task_ids,
                                   protocol_version=2, task_type=ACTION, business_type=BUSINESS)
    return {str(pk) for pk in filter_rpa_tasks(user, query, code).values_list("pk", flat=True)}


def get_progress(*, context, task_ids):
    result = []
    for task in scope(context).filter(pk__in=task_ids):
        event = task.step_logs.order_by("-id").first()
        result.append(dict(task_id=str(task.pk), status=task.status, wait_reason=task.wait_reason,
            step_code=event.step_name if event else "", checked=task.result.get("checked",
                event.progress["checked"] if event else None), total=len(task.payload["snapshot"]["rows"]),
            updated_at=task.updated_at.isoformat()))
    return result


def lookup(context, task_id, lock=False):
    qs = scope(context)
    task = (qs.select_for_update() if lock else qs).filter(pk=task_id).first()
    require(task, "FORBIDDEN")
    return task


@transaction.atomic
def cancel(*, context, task_id, request_id, reason):
    require(ident(request_id) and isinstance(reason, str) and reason.strip())
    task = lookup(context, task_id, True)
    if task.status in ("pending", "retrying"):
        task.status, task.wait_reason, task.finished_at = "cancelled", "CANCELLED", timezone.now()
    elif task.status in ("running", "claimed"):
        if task.task_type == LIVE and task.attempts.filter(
                last_success_step__in=["BEFORE_SUBMIT", "VERIFY_ACTIVITY", "REPORT"]).exists():
            return dict(status=task.status, cancel_requested=False, reason="SUBMISSION_STARTED")
        task.cancel_requested = True
    task.save()
    return dict(status=task.status, cancel_requested=task.cancel_requested)


def get_receipt(*, context, task_id):
    task = lookup(context, task_id)
    extra = {}
    if task.task_type == LIVE:
        extra = dict(activity_id=task.result.get("activity_id", ""), verified=task.result.get("verified", False))
    return dict(**extra, delivery_state=task.delivery_state, receipt_id=task.result.get("receipt_id"),
                finished_at=task.finished_at.isoformat() if task.finished_at else None)
