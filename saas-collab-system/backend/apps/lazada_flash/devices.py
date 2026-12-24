"""One active preview device per existing Lazada execution station."""
import hashlib
import re
import secrets

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.throttling import AnonRateThrottle

from apps.common.responses import success_response
from apps.rpa.models import RPAAgent, RPATask, RPATool
from .common import FlashView, audit

POLICY = "lazada-discovery"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def matches(value, saved):
    return bool(saved and secrets.compare_digest(digest(value), saved))


def private(data):
    response = success_response(data)
    response["Cache-Control"] = "no-store"
    return response


def busy(policy):
    return RPATask.objects.filter(
        tenant_id=policy.tenant_id, payload__binding__agent=policy.config["agent"],
        task_type__in=["lazada_flash_preview", "lazada_flash_execute"],
        status__in=["running", "claimed", "retrying"]).exists()


def check_device(request, policy):
    device = policy.config.get("device")
    if device is not None:
        if not isinstance(request.successful_authenticator, StationAuthentication):
            raise PermissionDenied("请使用已配对的站斧执行端。")
        if not device.get("active") or not secrets.compare_digest(device["key"], request.auth):
            raise PermissionDenied("执行端已停用或已迁移。")


class StationAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = get_authorization_header(request)
        if not header.startswith(b"Station "):
            return None
        raw = header[8:].decode("ascii", "ignore")
        if not re.fullmatch(r"[1-9][0-9]{0,17}\.[\w-]{43}", raw):
            raise AuthenticationFailed()
        policy = RPATool.objects.filter(pk=int(raw.split(".")[0]), code=POLICY, status="active").first()
        device = policy.config.get("device", {}) if policy else {}
        if not device.get("active") or not matches(raw, device.get("key")):
            raise AuthenticationFailed()
        agent = RPAAgent.objects.select_related("user").filter(
            tenant_id=policy.tenant_id, pk=policy.config["agent"], status="active",
            execution_mode="production", user__is_active=True, user__tenant_id=policy.tenant_id).first()
        if not agent:
            raise AuthenticationFailed()
        return agent.user, digest(raw)


class PairLimit(AnonRateThrottle):
    rate = "12/min"
    scope = "lazada_pair"


class PairDevice(FlashView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [PairLimit]

    @transaction.atomic
    def post(self, request):
        code, name = request.data.get("code"), request.data.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[\w .()-]{1,60}", name) or not name.strip():
            raise ValidationError("请填写有效设备名称。")
        if not isinstance(code, str) or not re.fullmatch(r"[1-9][0-9]{0,17}\.[A-F0-9]{24}", code):
            raise PermissionDenied("绑定码无效或已过期。")
        policy = RPATool.objects.select_for_update().filter(
            pk=int(code.split(".")[0]), code=POLICY, status="active").first()
        pair = policy.config.get("pair", {}) if policy else {}
        if pair.get("until", 0) <= timezone.now().timestamp() or not matches(code, pair.get("key")):
            raise PermissionDenied("绑定码无效或已过期。")
        from .bindings import station
        owner = get_user_model().objects.filter(pk=policy.config["owner"], tenant_id=policy.tenant_id, is_active=True).first()
        if not owner or station(owner).pk != policy.config["agent"]:
            raise PermissionDenied
        if busy(policy):
            raise ValidationError("有执行中的任务，请完成后再迁移。")
        key = f"{policy.pk}.{secrets.token_urlsafe(32)}"
        config = policy.config
        config.pop("pair")
        config.update(device=dict(name=name.strip(), active=True, key=digest(key)), heartbeat=0,
                      scan=True, pending=[], revision=config["revision"] + 1)
        policy.save(update_fields=["config", "updated_at"])
        audit(owner, "lazada_device_paired", policy, {"name": name.strip()})
        return private({"credential": key})


class DeviceAdmin(FlashView):
    @transaction.atomic
    def post(self, request):
        from .bindings import station
        agent = station(request.user)
        policy = RPATool.objects.select_for_update().filter(
            tenant_id=request.user.tenant_id, code=POLICY, status="active").first()
        if not policy:
            raise ValidationError("请先在绑定管理中点击重新检测。")
        config = policy.config
        if config["owner"] != request.user.pk or config["agent"] != agent.pk:
            raise PermissionDenied("请由原配置人管理此执行端。")
        op = request.data.get("op")
        result = {}
        if op == "issue":
            code = f"{policy.pk}.{secrets.token_hex(12).upper()}"
            config["pair"] = dict(key=digest(code), until=timezone.now().timestamp() + 600)
            result = {"code": code}
        elif op == "cancel":
            config.pop("pair", None)
        elif op == "disable":
            if busy(policy):
                raise ValidationError("请在任务结束后停用设备。")
            config.pop("pair", None)
            config.update(device={"active": False, "name": config.get("device", {}).get("name", "")},
                          heartbeat=0, pending=[], revision=config["revision"] + 1)
        else:
            raise ValidationError("无效设备操作。")
        policy.save(update_fields=["config", "updated_at"])
        audit(request.user, "lazada_device_" + op, policy)
        return private(result)
