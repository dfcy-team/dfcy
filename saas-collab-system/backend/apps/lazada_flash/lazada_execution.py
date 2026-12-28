from datetime import datetime, timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core import signing
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.common.responses import success_response
from apps.integrations.readonly_clients import LazadaReadonlyClient
from apps.rpa.models import RPATask, RPAAgent, RPATool
from apps.masterdata.models import StoreMaster
from apps.permissions.api_permissions import IsRPAAgent
from .transitions import change_history, ensure_clear
from .plans import route
from .devices import POLICY, StationAuthentication, check_device
from .automation import policy, recipients, notify, reserve_due
from .common import FlashView, audit, visible_stores
from .lazada_preview import preview, snapshot
from .lazada_views import require_running, nearest_slots, overview, authorization, lazada_store, preview_slots, rule_for, scheduled_activities


def plan(client, store, data, *, draft=False):
    rule = rule_for(store)
    start = datetime.strptime(data["start"], "%Y-%m-%d %H:%M:%S")
    now = timezone.now().astimezone(ZoneInfo(store.timezone))
    slots = preview_slots(now.replace(tzinfo=None), start.date(), rule.hours, list(scheduled_activities(client)))
    slot = next((s for s in slots if s["start"] == data["start"]), None)
    if not slot or slot["action"] not in ("ready", "check", "review"):
        raise ValidationError("时段不可执行。")
    source = data["source"]
    if not source.isdecimal() or not source.isascii() or len(source) > 24:
        raise ValidationError("来源活动无效。")
    result = preview(client, source, rule, now, require_finished=draft)
    if draft and data.get("snapshot") != snapshot(result):
        raise ValidationError("库存、商品或规则已变化，请重新预览。")
    rows = [dict(item_id=r["item_id"], sku_id=r["sku_id"], seller_sku=r["seller_sku"],
                 promotion=r["promotion"], price=r["price"], sku_quantity=r["quantity"],
                 **({"available": r["available"]} if draft else {}))
            for r in result["rows"] if not r["reason"]]
    if draft and "selection" in data:
        rows = edit_rows(rows, data["selection"])
    if not rows or len({(r["item_id"], r["seller_sku"]) for r in rows}) != len(rows):
        raise ValidationError("SKU 为空或无法唯一匹配。")
    return dict(slot=slot, source=source, rows=rows, discount=rule.discount_percent,
                stock=rule.stock, version=rule.version, store=store.code)


def edit_rows(rows, selection):
    if not isinstance(selection, list) or not selection or len(selection) > len(rows):
        raise ValidationError("请至少选择一个可参加的规格。")
    available = {(r["item_id"], r["sku_id"]): r for r in rows}
    chosen = []
    for change in selection:
        if not isinstance(change, dict):
            raise ValidationError("无效的规格。")
        row = available.pop((change["item_id"], change["sku_id"]), None)
        try:
            price = Decimal(str(change["price"]))
            qty, limit = change["quantity"], change["limit"]
            if (row is None or not price.is_finite() or not 0 < price < Decimal(row["promotion"])
                    or price.as_tuple().exponent < -2 or type(qty) is not int or not 1 <= qty <= row["available"]
                    or type(limit) is not int or not 0 <= limit <= qty):
                raise ValueError
        except (InvalidOperation, ValueError):
            raise ValidationError("所选规格不可用、重复或超出价格和库存范围。") from None
        chosen.append(dict(row, price=str(price), sku_quantity=qty, limit=limit))
    return chosen


def verified_outcome(client, saved, key, outcome):
    if outcome == "manual_required":
        return outcome
    slot = saved["slot"]
    if not key.isdecimal() or len(key) > 24 or (slot["activity_ids"] and key not in slot["activity_ids"]):
        return "manual_required"
    response = client._request("/rest/promotion/storeflashsale/get", {"id": key})
    item = response["data"]
    if (str(response["success"]).lower() != "true" or str(item["id"]) != key
            or item["period_start_time"] != slot["start"] or item["period_end_time"] != slot["end"]):
        return "manual_required"
    states = [state for _, _, state, activity in scheduled_activities(client) if activity == key]
    if outcome == "failed_suspended" and item["status"] == "SUSPEND" and states == ["SUSPEND"]:
        return outcome
    if outcome == "verified" and item["status"] == "NOT_START" and states == ["NOT_START"]:
        def values(rows):
            return sorted((str(r["item_id"]), str(r["sku_id"]), Decimal(str(r["price"])),
                           Decimal(str(r["sku_quantity"]))) for r in rows)
        if values(item["sku_model_list"]) == values(saved["rows"]):
            return outcome
    return "manual_required"




def binding(tenant_id, store_id):
    tool = get_object_or_404(RPATool, tenant_id=tenant_id, code=f"lazada-flash-{store_id}", status="active")
    agent = get_object_or_404(RPAAgent, pk=tool.config.get("agent_id"), tenant_id=tenant_id,
                              status="active", execution_mode="production", user__is_active=True)
    shop = tool.config.get("shop")
    if not isinstance(shop, str) or not shop.strip():
        raise PermissionDenied
    return agent, shop


DRAFT = "lazada_flash_preview"


def drafts(tenant_id, store_id):
    return RPATask.objects.filter(tenant_id=tenant_id, business_type="lazada_store",
                                  task_type=DRAFT, business_id=str(store_id), execution_mode="dry_run")


def draft_worker(agent, shop, store_id, data):
    tasks = drafts(agent.tenant_id, store_id).filter(
        payload__binding__agent=agent.pk, payload__binding__shop=shop, payload__store=data.get("store"))
    now = timezone.now()
    with transaction.atomic():
        if data["op"] == "claim_draft":
            task = tasks.select_for_update().filter(status="pending", created_at__gt=now - timedelta(minutes=5)).first()
            if not task:
                return success_response({"status": "empty"})
            task.claimed_by, task.started_at, task.claimed_at, task.status = agent, now, now, "running"
            task.save()
            result = dict(task.payload, task_id=task.pk)
            result.pop("binding")
            return success_response(result)
        task = get_object_or_404(tasks.select_for_update(), pk=data.get("task_id"), status="running", claimed_by=agent)
        expected = len(task.payload["rows"])
        checked, differences = data.get("verified"), data.get("differences")
        if (type(checked) is not int or checked not in (0, expected)
                or type(differences) is not int or not 0 <= differences <= checked):
            raise ValidationError("无效的预览结果。")
        ok = checked == expected and not differences
        task.status = "success" if ok else "failed"
        task.result = {"verified": expected if ok else 0, "differences": differences}
        task.finished_at = now
        task.save()
        return success_response(task.result)


def history(task):
    expired = task.status == "pending" and task.created_at < timezone.now() - timedelta(minutes=5)
    if task.task_type == DRAFT:
        expired = task.status in ("pending", "running") and task.created_at < timezone.now() - timedelta(minutes=5)
    return {"finished_at": task.finished_at, "planned": len(task.payload.get("rows", [])),
            "end": task.payload["slot"].get("end"), "notification": task.result.get("notification"), "scheduled": task.payload.get("scheduled", False),
            "preview": task.task_type == DRAFT, "verified": task.result.get("verified"),
            "differences": task.result.get("differences"), "source": task.payload.get("source"),
            "id": task.pk, "status": "cancelled" if expired else task.status, "start": task.payload["slot"]["start"],
            "activity_id": task.result.get("activity_id"), "created_at": task.created_at}


def executions(tenant_id, store_id):
    return RPATask.objects.filter(tenant_id=tenant_id, task_type="lazada_flash_execute",
                                  business_type="lazada_store", business_id=str(store_id),
                                  execution_mode="production")


class LazadaExecution(FlashView):
    def get(self, request, store_id):
        store = lazada_store(request.user, store_id)
        tasks = executions(store.tenant_id, store.pk) | drafts(store.tenant_id, store.pk)
        params = request.query_params
        if "snapshot" in params:
            task = get_object_or_404(tasks, pk=serializers.IntegerField(min_value=1).run_validation(params["snapshot"]))
            allowed = ("item_id", "sku_id", "seller_sku", "promotion", "price", "sku_quantity", "available", "limit")
            return success_response({"rows": [{k: r[k] for k in allowed if k in r} for r in task.payload.get("rows", [])]})
        if "page" not in params:
            return success_response({"rows": [history(t) for t in tasks.order_by("-id")[:20]]})
        page = serializers.IntegerField(min_value=1, max_value=10000).run_validation(params["page"])
        end = page * 50
        rows = [history(t) for t in tasks.order_by("-created_at", "-id")[:end+1]]
        rows.extend(change_history(store, end+1))
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return success_response({"rows": rows[end-50:end], "more": len(rows) > end})

    def post(self, request, store_id):
        return self.process(request, store_id, request.user)

    def process(self, request, store_id, operator, agent=None):
        store = lazada_store(operator, store_id)
        scoped = visible_stores(operator, "execute").filter(platform__platform_type="lazada", status="active")
        get_object_or_404(scoped, pk=store.pk)
        auth = authorization(request, store)
        if auth.region.upper() != "PH":
            raise PermissionDenied
        client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
        data = request.data
        op = data.get("op")
        if op in ("draft", "begin", "enqueue", "preview") and route(store.tenant_id, store_id) != "legacy":
            raise PermissionDenied("请通过执行批次发起预览。")
        tasks = executions(store.tenant_id, store.pk)
        if op in ("begin", "enqueue", "guard") and not (settings.FLASH_SALES_LIVE_ENABLED and settings.LAZADA_FLASH_LIVE_ENABLED):
            raise PermissionDenied("正式执行未启用。")
        try:
            if op == "draft":
                worker, shop = binding(store.tenant_id, store.pk)
                current = plan(client, store, data, draft=True)
                if current["slot"]["action"] != "ready":
                    raise ValidationError("只读复制预览仅支持空闲场次。")
                with transaction.atomic():
                    get_object_or_404(scoped.select_for_update(), pk=store.pk)
                    require_running(store)
                    pending = drafts(store.tenant_id, store_id).filter(status__in=["pending", "running"])
                    if pending.filter(created_at__gt=timezone.now() - timedelta(minutes=5)).exists():
                        raise ValidationError("店铺已有站斧预览，请查看执行记录。")
                    task = RPATask.objects.create(
                        tenant_id=store.tenant_id, task_type=DRAFT, business_type="lazada_store",
                        business_id=str(store.pk), execution_mode="dry_run", max_retry_count=0,
                        payload=dict(current, binding={"agent": worker.pk, "shop": shop}))
                    audit(request.user, "lazada_flash_draft", task, {"store_id": store.pk})
                    return success_response(history(task))
            if op in ("begin", "preview", "enqueue"):
                current = plan(client, store, data)
                slot = current["slot"]
                if op == "preview":
                    return success_response(dict(current, ticket=signing.dumps(
                        [operator.pk, store.pk, snapshot(current)], salt="lazada-execution")))
                queued = op == "enqueue"
                ticket = data.get("ticket")
                if not isinstance(ticket, str) or not ticket:
                    raise ValidationError("请先预览并核对执行方案。")
                try:
                    approved = signing.loads(ticket, salt="lazada-execution", max_age=300)
                except signing.BadSignature:
                    raise ValidationError("预览已过期，请重新核对。")
                if approved != [operator.pk, store.pk, snapshot(current)]:
                    raise ValidationError("预览已变化，请重新核对。")
                if queued:
                    worker, shop = binding(store.tenant_id, store.pk)
                if (data["store"] != store.code or data["action"] != slot["action"]
                        or data["targets"] != slot["activity_ids"] or data["count"] != len(current["rows"])
                        or data["discount"] != current["discount"] or data["stock"] != current["stock"]
                        or (slot["action"] == "review" and data.get("confirm_resume") is not True)):
                    raise ValidationError("时段、目标、规则或数量已变化，请重新核对。")
                with transaction.atomic():
                    get_object_or_404(scoped.select_for_update(), pk=store.pk)
                    require_running(store)
                    ensure_clear(store)
                    now = timezone.now()
                    tasks.filter(status="pending", created_at__lt=now - timedelta(minutes=5)).update(
                        status="cancelled", finished_at=now)
                    if tasks.filter(status__in=["pending", "running", "manual_required"]).exists():
                        raise ValidationError("店铺有未完成任务，请先核对。")
                    task = tasks.create(tenant_id=store.tenant_id, task_type="lazada_flash_execute",
                                        business_type="lazada_store", business_id=str(store.pk),
                                        execution_mode="production", status="pending" if queued else "running",
                                        max_retry_count=0, started_at=None if queued else timezone.now(),
                                        payload=dict(current, operator=operator.pk))
                    if hasattr(store, "operator_id"):
                        task.payload["notify_ids"] = recipients(store, policy(store))
                        task.save(update_fields=["payload"])
                    if queued:
                        task.payload["binding"] = {"agent": worker.pk, "shop": shop}
                        task.save(update_fields=["payload"])
                    audit(request.user, "lazada_flash_begin", task, {"store_id": store.pk, "slot": slot})
                return success_response(history(task) if queued else dict(current, task_id=task.pk))
            task = get_object_or_404(tasks, pk=int(data["task_id"]), status="running",
                                     payload__operator=operator.pk, claimed_by=agent)
            saved = task.payload
            slot = saved["slot"]
            if op == "guard":
                current = plan(client, store, dict(start=slot["start"], source=saved["source"]))
                expected = dict(saved)
                expected.pop("operator")
                expected.pop("binding", None)
                expected.pop("notify_ids", None)
                if data.get("activated") is True and slot["action"] == "review":
                    expected["slot"] = dict(slot, action="check")
                if current != expected:
                    raise ValidationError("活动或商品已变化，停止执行。")
                return success_response(current["slot"])
            if op == "lookup":
                hits = [{"id": key, "status": state} for a, b, state, key in scheduled_activities(client)
                        if str(a) == slot["start"] and str(b) == slot["end"]]
                return success_response({"hits": hits})
            if op == "detail":
                key = str(data["id"])
                if not key.isdecimal() or (slot["activity_ids"] and key not in slot["activity_ids"]):
                    raise ValidationError("目标不匹配。")
                result = client._request("/rest/promotion/storeflashsale/get", {"id": key})
                item = result["data"]
                if str(result["success"]).lower() != "true" or str(item["id"]) != key:
                    raise ValueError
                return success_response({k: item[k] for k in (
                    "id", "status", "period_start_time", "period_end_time", "sku_model_list")})
            if op == "finish":
                try:
                    outcome = verified_outcome(client, saved, str(data.get("id", "")), data["outcome"])
                except (KeyError, ValueError, TypeError, InvalidOperation, OSError, ValidationError):
                    outcome = "manual_required"
                status = {"verified": "success", "failed_suspended": "failed",
                          "manual_required": "manual_required"}[outcome]
                with transaction.atomic():
                    task = get_object_or_404(tasks.select_for_update(), pk=task.pk, status="running")
                    task.status = status
                    task.result = {"outcome": outcome, "activity_id": str(data.get("id", ""))[:24]}
                    task.finished_at = timezone.now()
                    task.save()
                    audit(request.user, "lazada_flash_finish", task, task.result)
                    if task.payload.get("notify_ids"):
                        transaction.on_commit(lambda: notify(task.pk), robust=True)
                return success_response(task.result)
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            raise ValidationError("无法核实执行参数或平台数据。") from None
        raise ValidationError("无效的执行步骤。")


def scheduled_preview(agent, shop, store_id, code):
    if route(agent.tenant_id, store_id) != "legacy":
        return
    config = reserve_due(agent.tenant_id, store_id)
    if not config:
        return
    operator = get_object_or_404(get_user_model(), tenant_id=agent.tenant_id, pk=config.operator_id, is_active=True)
    store = lazada_store(operator, store_id)
    if store.code != code:
        raise PermissionDenied
    get_object_or_404(visible_stores(operator, "execute"), pk=store_id)
    request = SimpleNamespace(user=operator)
    auth = authorization(request, store)
    if auth.region.upper() != "PH":
        raise PermissionDenied
    client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
    rule = rule_for(store)
    events = list(scheduled_activities(client))
    now = timezone.now().astimezone(ZoneInfo(store.timezone))
    source = overview(client, rule, now.replace(tzinfo=None), events)["source"]
    if not source:
        return
    slot = next(s for s in nearest_slots(now.replace(tzinfo=None), rule.hours, events) if s.get("recommended"))
    if slot["action"] == "review":
        return  # Never copy over a suspended activity or skip to a later slot.
    result = preview(client, source, rule, now, require_finished=True)
    current = plan(client, store, dict(start=slot["start"], source=source, snapshot=snapshot(result)), draft=True)
    if current["slot"]["action"] != "ready":
        return
    with transaction.atomic():
        lazada_store(operator, store_id, lock=True)
        require_running(store)
        if policy(store).version != config.version or drafts(agent.tenant_id, store_id).filter(
                status__in=["pending", "running"], created_at__gt=timezone.now()-timedelta(minutes=5)).exists():
            return
        task = RPATask.objects.create(tenant_id=agent.tenant_id, business_type="lazada_store",
            business_id=str(store_id), execution_mode="dry_run", task_type=DRAFT, max_retry_count=0,
            payload=dict(current, scheduled=True, binding={"agent": agent.pk, "shop": shop}))
        audit(operator, "lazada_scheduled_preview", task, {"store_id": store_id})


class LazadaWorker(LazadaExecution):
    authentication_classes = [StationAuthentication, *FlashView.authentication_classes]
    permission_classes = [IsRPAAgent]
    http_method_names = ["post"]

    def post(self, request, store_id):
        agent, shop = binding(request.user.tenant_id, store_id)
        data = request.data
        if agent.user_id != request.user.pk or data.get("shop") != shop:
            raise PermissionDenied
        tasks = executions(agent.tenant_id, store_id).filter(
            payload__binding__agent=agent.pk, payload__binding__shop=shop, payload__store=data.get("store"))
        op = data.get("op")
        if isinstance(getattr(request, "successful_authenticator", None), StationAuthentication):
            if op not in ("claim_draft", "finish_draft") or data.get("poll_schedule"):
                raise PermissionDenied("该设备仅允许核对预览。")
        if op in ("claim", "claim_draft"):
            config = RPATool.objects.get(tenant_id=agent.tenant_id, code=f"lazada-flash-{store_id}").config
            if "mall" in config:
                from .bindings import authorized
                auth = authorized(get_object_or_404(StoreMaster, tenant_id=agent.tenant_id,
                                                    pk=store_id, code=data.get("store"), status="active"))
                if (not auth or config["seller"] != auth.platform_store_id
                        or data.get("seller") != config["seller"] or data.get("mall") != config["mall"]):
                    raise PermissionDenied("请重新核验站斧环境及卖家身份。")
        if op in ("claim_draft", "finish_draft"):
            return self.preview_task(request, agent, shop, store_id, data)
        return self.production_task(request, store_id, tasks, agent, op, data)

    @transaction.atomic
    def preview_task(self, request, agent, shop, store_id, data):
        if data["op"] == "claim_draft" and route(agent.tenant_id, store_id) != "legacy":
            return success_response({"task": None})
        policy = RPATool.objects.select_for_update().filter(tenant_id=agent.tenant_id, code=POLICY).first()
        if policy:
            check_device(request, policy)
        if data["op"] == "claim_draft" and data.get("poll_schedule") is True:
            scheduled_preview(agent, shop, store_id, data.get("store"))
        return draft_worker(agent, shop, store_id, data)

    def production_task(self, request, store_id, tasks, agent, op, data):
        if op == "claim":
            if not (settings.FLASH_SALES_LIVE_ENABLED and settings.LAZADA_FLASH_LIVE_ENABLED):
                raise PermissionDenied
            with transaction.atomic():
                policy = RPATool.objects.select_for_update().filter(tenant_id=agent.tenant_id, code=POLICY).first()
                if policy:
                    check_device(request, policy)
                task = tasks.select_for_update().filter(status="pending").first()
                if not task:
                    return success_response({"status": "empty"})
                now = timezone.now()
                if task.created_at < now - timedelta(minutes=5):
                    task.status, task.finished_at = "cancelled", now
                    task.save()
                    return success_response({"status": "expired"})
                task.claimed_by = agent
                task.started_at = task.claimed_at = now
                task.status = "running"
                task.save()
                audit(request.user, "lazada_flash_claim", task, {"store_id": store_id})
                result = dict(task.payload, task_id=task.pk)
                result.pop("operator")
                result.pop("binding")
                return success_response(result)
        if op not in ("guard", "lookup", "detail", "finish"):
            raise PermissionDenied
        task = get_object_or_404(tasks, pk=data.get("task_id"), claimed_by=agent, status="running")
        operator = get_object_or_404(get_user_model(), pk=task.payload["operator"], tenant_id=agent.tenant_id)
        return self.process(request, store_id, operator, agent)
