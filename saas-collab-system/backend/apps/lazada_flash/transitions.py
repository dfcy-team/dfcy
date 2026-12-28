"""Seller-confirmed state changes. Never create, copy or update an activity here."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.audit.models import OperationLog
from apps.common.responses import success_response, error_response
from apps.integrations.live_providers import _lazada_sign
from apps.integrations.readonly_clients import LazadaReadonlyClient, get_runtime_platform_config
from .common import FlashView, audit, authorized_stores, visible_stores
from .lazada_preview import preview, snapshot
from .lazada_views import authorization, rule_for, scheduled_activities

SALT = "lazada-flash-transition-v1"
DATE = "%Y-%m-%d %H:%M:%S"


def detail(client, key):
    result = client._request("/rest/promotion/storeflashsale/get", {"id": key})
    if str(result["success"]).lower() != "true" or str(result["data"]["id"]) != key:
        raise ValidationError("平台活动编号不一致。")
    return result["data"]


def values(rows):
    return sorted((str(x["item_id"]), str(x["sku_id"]), Decimal(str(x["price"])),
                   Decimal(str(x["sku_quantity"]))) for x in rows)


def fingerprint(rows):
    return snapshot(sorted(rows, key=lambda x: (str(x["item_id"]), str(x["sku_id"]))))


def review(client, store, key, action):
    item = detail(client, key)
    now = timezone.now().astimezone(ZoneInfo(store.timezone))
    start, end = (datetime.strptime(item[k], DATE) for k in ("period_start_time", "period_end_time"))
    state = item["status"]
    local = now.replace(tzinfo=None)
    if end <= local or start >= end:
        raise ValidationError("活动已结束或时间无效。")
    rows = item["sku_model_list"]
    if action == "activate":
        if state != "SUSPEND" or not rows:
            raise ValidationError("只能启用有商品的已暂停活动。")
        planned = preview(client, key, rule_for(store), now)["rows"]
        if (any(x["reason"] for x in planned) or
                values(rows) != values([dict(x, sku_quantity=x["quantity"]) for x in planned])):
            raise ValidationError("商品、促销价或库存不符合店铺规则，请先重新设置原活动。")
    elif action != "deactivate" or state not in ("NOT_START", "ONGOING"):
        raise ValidationError("仅能暂停待开始或进行中的活动。")
    return dict(id=key, store=store.pk, code=store.code, action=action, status=state,
                start=item["period_start_time"], end=item["period_end_time"], count=len(rows),
                fingerprint=fingerprint(rows), future=start > local)


def verified(client, plan):
    item = detail(client, plan["id"])
    expected = ("NOT_START", "ONGOING") if plan["action"] == "activate" else ("SUSPEND",)
    if (item["status"] not in expected or item["period_start_time"] != plan["start"]
            or item["period_end_time"] != plan["end"] or fingerprint(item["sku_model_list"]) != plan["fingerprint"]):
        return False
    found = [(a, b, state) for a, b, state, key in scheduled_activities(client) if key == plan["id"]]
    return found == [(datetime.strptime(plan["start"], DATE), datetime.strptime(plan["end"], DATE), item["status"])]


def send_once(client, plan):
    auth = client.authorization
    path = "/rest/promotion/storeflashsale/" + plan["action"]
    app = client.platform_config.get("app_key") or get_runtime_platform_config("lazada").get("app_id")
    ref = auth.credential_id or client.config.credential_id or client.platform_config.get("app_secret_reference")
    if plan["action"] not in ("activate", "deactivate") or not app or not ref or auth.region.upper() != "PH":
        raise ValidationError("请核对站点授权。")
    params = dict(id=plan["id"], app_key=app, sign_method="sha256",
                  access_token=client.custody.retrieve_access_token(auth.token_id),
                  timestamp=int(timezone.now().timestamp()*1000))
    params["sign"] = _lazada_sign(path, params, client.custody.retrieve_secret(ref))
    response = client.http.request("POST", "https://api.lazada.com.ph" + path, form_body=params, retry=False,
                        connect_timeout=client.config.connect_timeout_seconds,
                        read_timeout=client.config.read_timeout_seconds, diagnostic_platform="lazada")


    body = response.json()
    return str(body.get("success")).lower() == "false"


def changes(store):
    return OperationLog.objects.filter(tenant_id=store.tenant_id, module="marketing", object_type="flash_sales",
                                       object_id=str(store.pk), action__in=["lz_state_intent", "lz_state_verified",
                                                                          "lz_state_rejected"])


def change_history(store, limit):
    events = list(changes(store).order_by("-pk")[:limit*2])
    results = {e.after_data["intent"]: e for e in events if e.action != "lz_state_intent"}
    for event in events:
        if event.action != "lz_state_intent":
            continue
        plan = event.after_data
        result = results.get(event.pk)
        state = ("success" if result.action == "lz_state_verified" else "failed") if result else "manual_required"
        yield dict(id=f"A{event.pk}", activity_id=plan["id"], transition=plan["action"], status=state,
                   start=plan["start"], end=plan["end"], created_at=event.created_at, planned=plan["count"],
                   finished_at=result.created_at if result else None,
                   verified=plan["count"] if state == "success" else None)


def last_change(store):
    return changes(store).order_by("-pk").first()


def activity_version(store, key):
    return changes(store).filter(after_data__id=key).order_by("-pk").values_list("pk", flat=True).first() or 0


def ensure_clear(store):
    last = last_change(store)
    if last and last.action == "lz_state_intent":
        raise ValidationError("上次切换尚未确认，请先重新核对原活动。")
    return last.pk if last else 0


class ActivityTransition(FlashView):
    def post(self, request, store_id):
        from .lazada_execution import executions, drafts
        from .models import LazadaFlashStoreTask
        from .plans import route
        user, data = request.user, request.data
        scope = authorized_stores(visible_stores(user).filter(
            pk__in=visible_stores(user, "execute").values("pk"), platform__platform_type="lazada",
            status="active"), user.tenant_id)
        store = get_object_or_404(scope, pk=store_id)
        auth = authorization(request, store)
        if auth.region.upper() != "PH":
            raise PermissionDenied("仅支持菲律宾站。")
        client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
        key = serializers.RegexField(r"^[0-9]{1,24}\Z").run_validation(data.get("id"))
        op = serializers.ChoiceField(["review", "apply", "verify"]).run_validation(data.get("op"))
        if op == "verify":
            last = last_change(store)
            if not last or last.action != "lz_state_intent" or last.after_data["id"] != key:
                raise ValidationError("没有该场次待核对的切换。")
            return self.confirm(user, store, client, last.after_data, last.pk)
        if route(store.tenant_id, store.pk) == "drain":
            raise ValidationError("店铺正在切换执行通道。")
        action = serializers.ChoiceField(["activate", "deactivate"]).run_validation(data.get("action"))
        pending = last_change(store)
        if pending and pending.action == "lz_state_intent":
            return error_response("LAZADA_STATE_UNKNOWN", "上次操作尚未确认，请到执行记录重新核对。", status=409)
        version = activity_version(store, key)
        try:
            plan = review(client, store, key, action)
        except (TypeError, KeyError, InvalidOperation, ValueError, OSError, AttributeError):
            raise ValidationError("未能核实活动或商品，未执行切换。") from None
        approval = [user.pk, user.tenant_id, auth.pk, version, data.get("batch") is True, snapshot(plan)]
        if op == "review":
            return success_response(dict(plan, ticket=signing.dumps(approval, salt=SALT)))
        if not (settings.FLASH_SALES_LIVE_ENABLED and settings.LAZADA_FLASH_LIVE_ENABLED):
            raise PermissionDenied("正式执行未启用。")
        try:
            approved = signing.loads(str(data.get("ticket", "")), salt=SALT, max_age=300)
        except signing.BadSignature:
            raise ValidationError("请重新核对活动。") from None
        if approved != approval or (data.get("batch") is not False and not plan["future"]):
            raise ValidationError("批量仅支持未来场次，或预览已变化。")
        with transaction.atomic():
            get_object_or_404(scope.select_for_update(), pk=store.pk)
            ensure_clear(store)
            if activity_version(store, key) != version or executions(store.tenant_id, store.pk).filter(
                    status__in=["pending", "running", "manual_required"]).exists():
                raise ValidationError("该店铺仍有任务或活动已变化。")
            if (drafts(store.tenant_id,store.pk).filter(status__in=["pending","running"],
                    created_at__gt=timezone.now()-timedelta(minutes=5)).exists()
                    or LazadaFlashStoreTask.objects.filter(tenant_id=store.tenant_id,store_id=store.pk,
                        state__in=["deferred","preparing","waiting","running","manual_required"]).exists()):
                raise ValidationError("店铺有未决预览任务。")
            audit(user, "lz_state_intent", store, plan)
            intent = last_change(store).pk
        try:
            rejected = send_once(client, plan)
        except Exception:
            # Transport errors can occur after the platform accepted the write. Never replay it.
            rejected = False
        if rejected:
            with transaction.atomic():
                get_object_or_404(scope.select_for_update(), pk=store.pk)
                if last_change(store).pk == intent:
                    audit(user, "lz_state_rejected", store, dict(plan, intent=intent))
            return error_response("LAZADA_STATE_REJECTED", "平台拒绝切换，已停止后续处理。", status=409)
        return self.confirm(user, store, client, plan, intent)

    def confirm(self, user, store, client, plan, intent):
        try:
            ok = verified(client, plan)
        except Exception:
            ok = False
        if not ok:
            return error_response("LAZADA_STATE_UNKNOWN", "平台结果待核对，请勿重复操作。", status=409)
        with transaction.atomic():
            type(store).objects.select_for_update().get(pk=store.pk)
            if last_change(store).pk == intent:
                audit(user, "lz_state_verified", store, dict(plan, intent=intent))
        return success_response(dict(id=plan["id"], verified=True))
