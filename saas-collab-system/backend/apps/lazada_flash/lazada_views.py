from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError

from apps.common.responses import error_response, success_response
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.integrations.readonly_clients import LazadaReadonlyClient
from apps.rpa.models import RPAAgent, RPATool
from .common import FlashView, audit, authorized_stores, visible_stores
from .models import LazadaRule, LazadaAutomation
from .automation import settings_data, save_settings


def authorization(request, store):
    auths = list(MarketplaceStoreAuthorization.objects.filter(
        tenant_id=request.user.tenant_id, store=store, platform="lazada", status="active"
    ).select_related("integration_config")[:2])
    if len(auths) != 1:
        raise ValidationError("请检查该店铺的 Lazada 授权。")
    return auths[0]


class LazadaWorkspace(FlashView):
    def get(self, request):
        stores = visible_stores(request.user).filter(platform__platform_type="lazada", status="active")
        params = request.query_params
        if "store_id" not in params:
            stores = authorized_stores(stores, request.user.tenant_id)
            rows = list(stores.order_by("code").values("id", "code", "name", "timezone"))
            if rows:
                add_configurations(rows, request.user.tenant_id)
            return success_response({"stores": rows})
        try:
            store_id = int(params["store_id"])
            page = int(params.get("page", 1))
            if not 0 < store_id < 2**63 or not 0 < page <= 100000:
                raise ValueError
        except ValueError:
            raise ValidationError("店铺或页码无效。") from None
        store = get_object_or_404(stores, pk=store_id)
        status = serializers.ChoiceField(choices=["NOT_START", "ONGOING", "SUSPEND", "FINISH", ""]).run_validation(
            params.get("status", ""))
        key = params.get("activity_id")
        if key is not None:
            key = serializers.RegexField(r"^[0-9]{1,24}$").run_validation(key)
        auth = authorization(request, store)
        try:
            client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
            if key:
                result = client._request("/rest/promotion/storeflashsale/get", {"id": key})
                if str(result["success"]).lower() != "true" or str(result["data"]["id"]) != key:
                    raise ValueError
                items = [result["data"]] if not status or result["data"]["status"] == status else []
                data = {"total": len(items), "data_list": items}
            else:
                query = {"cur_page": str(page), "page_size": "10"}
                if status:
                    query["status"] = status
                result = client._request("/rest/promotion/storeflashsale/list", query)
                if str(result["success"]).lower() != "true":
                    raise ValueError
                data = result["data"]
            rows = [{"id": str(item["id"]), "start": item["period_start_time"],
                     "end": item["period_end_time"], "status": item["status"],
                     "sku_count": len(item["sku_model_list"])} for item in data["data_list"]]
            return success_response({"rows": rows, "total": int(data["total"])})
        except (ValidationError, KeyError, ValueError, TypeError, OSError):
            return error_response("LAZADA_READ_FAILED", "读取闪购失败，请检查店铺授权或稍后重试。", status=502)


class RuleFields(serializers.Serializer):
    discount_percent = serializers.IntegerField(min_value=1, max_value=90)
    stock = serializers.IntegerField(min_value=1, max_value=999999)
    hours = serializers.ListField(child=serializers.ChoiceField(choices=(0, 6, 12, 18)),
                                  allow_empty=False, max_length=4)
    version = serializers.IntegerField(min_value=0)

    def validate_hours(self, hours):
        if len(set(hours)) != len(hours):
            raise ValidationError("场次不能重复。")
        return sorted(hours)


def add_configurations(rows, tenant_id):
    ids = [row["id"] for row in rows]
    rules = {r.store_id: r for r in LazadaRule.objects.filter(tenant_id=tenant_id, store_id__in=ids)}
    tools = dict(RPATool.objects.filter(
        tenant_id=tenant_id, status="active", code__in=[f"lazada-flash-{i}" for i in ids]
    ).values_list("code", "config"))
    agents = set(RPAAgent.objects.filter(
        tenant_id=tenant_id, status="active", execution_mode="production", user__is_active=True
    ).values_list("id", flat=True))
    policies = {x.store_id: x for x in LazadaAutomation.objects.filter(tenant_id=tenant_id, store_id__in=ids)}
    for row in rows:
        policy = policies.get(row["id"])
        row["scheduled"] = bool(policy and policy.enabled)
        row["notification"] = policy.mode if policy else "disabled"
        config = tools.get("lazada-flash-" + str(row["id"])) or {}
        shop = config.get("shop")
        row["bound"] = (type(config.get("agent_id")) is int and config["agent_id"] in agents
                        and isinstance(shop, str) and bool(shop.strip()))
        row["rule"] = RuleFields(rules.get(row["id"]) or LazadaRule(hours=[0, 6, 12, 18])).data


def rule_for(store):
    return LazadaRule.objects.filter(tenant_id=store.tenant_id, store=store).first() or LazadaRule(
        tenant_id=store.tenant_id, store=store, hours=[0, 6, 12, 18])


def lazada_store(user, store_id, *, lock=False):
    stores = visible_stores(user).filter(platform__platform_type="lazada", status="active")
    if lock:
        stores = stores.filter(pk__in=visible_stores(user, "configure").values("pk")).select_for_update()
    return get_object_or_404(stores, pk=store_id)


class LazadaRules(FlashView):
    def get(self, request, store_id):
        store = lazada_store(request.user, store_id)
        if request.query_params.get("automation") == "1":
            get_object_or_404(visible_stores(request.user, "configure"), pk=store_id)
            return success_response(settings_data(store))
        return success_response(RuleFields(rule_for(store)).data)

    @transaction.atomic
    def put(self, request, store_id):
        store = lazada_store(request.user, store_id, lock=True)
        if request.data.get("automation") is True:
            return success_response(save_settings(request, store))
        rule = rule_for(store)
        fields = RuleFields(data=request.data)
        fields.is_valid(raise_exception=True)
        values = fields.validated_data
        if values["version"] != rule.version:
            return error_response("CONFLICT", "规则已更新，请重新加载。", status=409)
        rule.discount_percent = values["discount_percent"]
        rule.stock = values["stock"]
        rule.hours = values["hours"]
        rule.version += 1
        rule.save()
        data = RuleFields(rule).data
        audit(request.user, "lazada_flash_rule_saved", rule, {**data, "store_id": store_id})
        return success_response(data)


def scheduled_activities(client):
    for state in ("NOT_START", "ONGOING", "SUSPEND"):
        seen = set()
        page = 1
        while True:
            result = client._request("/rest/promotion/storeflashsale/list", {
                "status": state, "cur_page": str(page), "page_size": "10",
            })
            if str(result["success"]).lower() != "true":
                raise ValueError
            data = result["data"]
            total = int(data["total"])
            for row in data["data_list"]:
                key = str(row["id"])
                if key in seen or row["status"] != state:
                    raise ValueError
                seen.add(key)
                start = datetime.strptime(row["period_start_time"], "%Y-%m-%d %H:%M:%S")
                end = datetime.strptime(row["period_end_time"], "%Y-%m-%d %H:%M:%S")
                if end <= start:
                    raise ValueError
                yield start, end, state, key
            if len(seen) == total:
                break
            if len(seen) > total or not data["data_list"]:
                raise ValueError
            page += 1


def preview_slots(now, day, hours, activities):
    slots = []
    for hour in hours:
        start = datetime.combine(day, datetime.min.time()).replace(hour=hour)
        end = start + timedelta(hours=6)
        hits = [(a, b, state, key) for a, b, state, key in activities if a < end and b > start]
        action = "ready"
        if start <= now:
            action = "past"
        elif len(hits) > 1 or (hits and hits[0][:2] != (start, end)):
            action = "conflict"
        elif hits:
            action = {"SUSPEND": "review", "NOT_START": "check", "ONGOING": "skip"}[hits[0][2]]
        slots.append({"start": start.isoformat(" "), "end": end.isoformat(" "), "action": action,
                      "activity_ids": [hit[3] for hit in hits]})
    return slots


def nearest_slots(now, hours, activities):
    if not hours:
        raise ValueError
    day = now.date()
    while True:
        slots = preview_slots(now, day, sorted(hours), activities)
        for slot in slots:
            if slot["action"] in ("review", "ready"):
                slot["recommended"] = True
                return slots
        day += timedelta(days=1)


def overview(client, rule, now, activities):
    result = client._request("/rest/promotion/storeflashsale/list", {
        "status": "FINISH", "cur_page": "1", "page_size": "10",
    })
    if str(result["success"]).lower() != "true":
        raise ValueError
    sources = result["data"]["data_list"]
    if any(a["status"] != "FINISH" or not str(a["id"]).isdecimal() for a in sources):
        raise ValueError
    source = max(sources, key=lambda a: a["period_end_time"], default=None)
    scheduled = sorted((a, b, state, key) for a, b, state, key in activities if b > now)
    return {
        "rule": RuleFields(rule).data,
        "source": str(source["id"]) if source else None,
        "scheduled": [{"id": key, "start": a.isoformat(" "), "end": b.isoformat(" "), "status": state}
                      for a, b, state, key in scheduled],
    }


class LazadaSlots(FlashView):
    def get(self, request, store_id):
        store = lazada_store(request.user, store_id)
        day = serializers.DateField(allow_null=True).run_validation(request.query_params.get("day"))
        rule = rule_for(store)
        auth = authorization(request, store)
        try:
            zone = ZoneInfo(store.timezone)
            client = LazadaReadonlyClient(auth.integration_config, authorization=auth)
            activities = list(scheduled_activities(client))
            now = timezone.now().astimezone(zone).replace(tzinfo=None)
            slots = (preview_slots(now, day, rule.hours, activities) if day else
                     nearest_slots(now, rule.hours, activities))
            extra = overview(client, rule, now, activities) if request.query_params.get("overview") == "1" else {}
        except (ValidationError, KeyError, ValueError, TypeError, OSError, ZoneInfoNotFoundError):
            return error_response("LAZADA_PREVIEW_FAILED", "时区或活动数据不完整，无法预览。", status=502)
        return success_response({"slots": slots, "version": rule.version, **extra})
