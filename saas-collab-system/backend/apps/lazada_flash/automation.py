"""Shop-scoped automatic previews. Formal submission always needs a separate confirmation."""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.integrations.models import FeishuConnection, FeishuIdentity
from apps.integrations.feishu_delivery import FeishuMessageService
from apps.rpa.models import RPATask
from .common import audit, visible_stores
from .models import LazadaAutomation


class Schedule(serializers.Serializer):
    time = serializers.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    day = serializers.DateField(required=False, allow_null=True)
    enabled = serializers.BooleanField(default=False)


class Policy(serializers.ModelSerializer):
    schedules = Schedule(many=True, max_length=48)
    mode = serializers.ChoiceField(choices=["owner", "custom", "fallback", "disabled"])
    recipients = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=50)
    fallback = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=50)

    class Meta:
        model = LazadaAutomation
        fields = ["version", "enabled", "schedules", "mode", "recipients", "fallback"]

    def validate_schedules(self, rows):
        keys = set()
        for row in rows:
            row["day"] = str(row["day"]) if row.get("day") else None
            key = row["day"], row["time"]
            if key in keys:
                raise ValidationError("时间点重复。")
            keys.add(key)
            if row["enabled"] and row["day"] and " ".join(key) <= minute():
                raise ValidationError("单次计划必须在未来。")
        return rows


def minute():
    return timezone.now().astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")


def people(tenant_id):
    return FeishuIdentity.objects.filter(tenant_id=tenant_id, user__tenant_id=tenant_id,
        user__is_active=True, user__user_type="internal", status="active").exclude(open_id="")


def policy(store):
    return LazadaAutomation.objects.filter(store_id=store.pk, tenant_id=store.tenant_id).first() or (
        LazadaAutomation(store_id=store.pk, tenant_id=store.tenant_id))


def recipients(store, config):
    if config.mode == "disabled":
        return []
    primary = {"custom": config.recipients, "owner": [store.operator_id], "fallback": []}[config.mode]
    valid = people(store.tenant_id)
    users = list(valid.filter(user_id__in=primary).values_list("user_id", flat=True))
    return users or list(valid.filter(user_id__in=config.fallback).values_list("user_id", flat=True))


def settings_data(store):
    config = policy(store)
    available = people(store.tenant_id).values("user_id", "user__full_name", "user__username")
    return dict(Policy(config).data, people=[dict(id=x["user_id"], name=x["user__full_name"] or
                x["user__username"]) for x in available], actual=recipients(store, config))


def save_settings(request, store):
    config = policy(store)
    fields = Policy(data=request.data)
    fields.is_valid(raise_exception=True)
    data = fields.validated_data
    if data.get("version") != config.version:
        raise ValidationError("配置已变化，请刷新。")
    if data.get("enabled") and not visible_stores(request.user, "execute").filter(pk=store.pk).exists():
        raise ValidationError("启用定时计划需要店铺执行权限。")
    ids = set(data["recipients"] + data["fallback"])
    if ids and set(people(store.tenant_id).filter(user_id__in=ids).values_list("user_id", flat=True)) != ids:
        raise ValidationError("飞书接收人不可用。")
    if data["mode"] == "custom" and not data["recipients"]:
        raise ValidationError("请选择自定义人员。")
    if data["mode"] == "fallback" and not data["fallback"]:
        raise ValidationError("请设置兜底人员。")
    for key, value in data.items():
        setattr(config, key, value)
    config.version += 1
    config.operator_id = request.user.pk
    config.save()
    audit(request.user, "lazada_flash_settings", config, {"store_id": store.pk, "version": config.version})
    return settings_data(store)


def reserve_due(tenant_id, store_id):
    tick = minute()
    day, clock = tick.split()
    with transaction.atomic():
        config = LazadaAutomation.objects.select_for_update().filter(
            tenant_id=tenant_id, store_id=store_id, enabled=True).first()
        if not config or config.last_tick == tick:
            return None
        if not any(x["enabled"] and x["time"] == clock and x.get("day") in (None, day)
                   for x in config.schedules):
            return None
        config.last_tick = tick
        config.save(update_fields=["last_tick"])
        return config


def notify(task_id):
    task = RPATask.objects.get(pk=task_id, task_type="lazada_flash_execute", execution_mode="production")
    ids = task.payload.get("notify_ids", [])
    if not ids:
        return
    result = "已发送"
    try:
        connection = FeishuConnection.objects.get(tenant_id=task.tenant_id, enabled=True)
        users = list(people(task.tenant_id).filter(user_id__in=ids))
        if len(users) != len(ids):
            raise ValueError
        for identity in users:
            text = f"Lazada {task.payload['store']} 闪购 {task.payload['slot']['start']} · {task.result['outcome']}"
            FeishuMessageService().send(connection, identity.open_id, "text", {"text": text},
                                        f"lazada-flash:{task.pk}:{identity.user_id}")
    except Exception:
        result = "未确认，请核对"
    task.result["notification"] = result
    task.save(update_fields=["result"])
