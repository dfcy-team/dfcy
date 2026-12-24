import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.common.responses import success_response
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.permissions.api_permissions import IsRPAAgent
from apps.rpa.models import RPAAgent, RPATool, RPATask
from .common import FlashView, audit, authorized_stores, visible_stores

from .devices import POLICY, StationAuthentication, check_device

STATES = {"missing", "duplicate", "unverified"}


def scope(user):
    stores = visible_stores(user, "configure").filter(
        status="active", platform__platform_type="lazada", code__iregex=r"^LZ[1-9][0-9]*PH$",
        pk__in=visible_stores(user).values("pk"))
    return authorized_stores(stores, user.tenant_id)


def tools(tenant):
    return RPATool.objects.filter(tenant_id=tenant, code__startswith="lazada-flash-")


def station(user):
    ids = tools(user.tenant_id).filter(status="active", code__in=[
        f"lazada-flash-{pk}" for pk in scope(user).values_list("pk", flat=True)
    ]).values_list("config__agent_id", flat=True)
    agents = list(RPAAgent.objects.filter(tenant_id=user.tenant_id, status="active", execution_mode="production",
                                          user__is_active=True, pk__in=list(ids))[:2])
    if len(agents) != 1:
        raise ValidationError("需有唯一的已绑定站斧执行端。")
    return agents[0]


def authorized(store):
    rows = list(MarketplaceStoreAuthorization.objects.filter(
        tenant_id=store.tenant_id, store=store, platform="lazada", status="active")[:2])
    if len(rows) != 1 or rows[0].region.lower() != "ph":
        return None
    auth = rows[0]
    if auth.expires_at and auth.expires_at <= timezone.now():
        return None
    return auth


def identity(store, auth, report, current):
    shop, mall = report.get("shop"), report.get("mall")
    if isinstance(report.get("state"), str) and report["state"] in STATES:
        return report["state"]
    if (report.get("state") != "candidate" or not isinstance(shop, str) or len(shop) > 150
            or not isinstance(mall, str) or not mall.strip() or len(mall) > 120):
        return "unverified"
    number = re.fullmatch(r"(?:LAZADA|LZ)([1-9]\d*)(?:号店)?PH(?:[(（][^()（）]*[)）])?",
                          re.sub(r"\s+", "", shop).upper())
    if not number or "LZ" + number[1] + "PH" != store.code.upper():
        return "mismatch"
    if not auth or not auth.platform_store_id.isdigit() or report.get("seller") != auth.platform_store_id:
        return "mismatch"
    if current and (current.get("shop") != shop or current.get("mall", mall) != mall):
        return "conflict"
    return "verified"


class Bindings(FlashView):
    def get(self, request):
        user = request.user
        allowed = list(scope(user).order_by("code"))
        policy = RPATool.objects.filter(tenant_id=user.tenant_id, code=POLICY).first()
        config = policy.config if policy else {}
        rows = []
        existing = {t.code: t.config for t in tools(user.tenant_id).filter(status="active")}
        for store in allowed:
            entry = existing.get(f"lazada-flash-{store.pk}", {})
            result = config.get("results", {}).get(str(store.pk), {})
            rows.append(dict(id=store.pk, code=store.code, shop=entry.get("shop", ""),
                             state=result.get("state", "pending"), checked=result.get("checked")))
        online = bool(policy and config.get("heartbeat", 0) > timezone.now().timestamp() - 180)
        device = config.get("device", {})
        return success_response(dict(stores=rows, online=online, enabled=bool(config.get("enabled")),
                                     device=device.get("name", ""), disabled=device.get("active") is False,
                                     heartbeat=config.get("heartbeat"), paired=bool(device.get("active")),
                                     pairing=config.get("pair", {}).get("until", 0) > timezone.now().timestamp()))

    @transaction.atomic
    def post(self, request):
        user = request.user
        agent = station(user)
        op = request.data.get("op")
        if op not in ("enable", "disable", "scan"):
            raise ValidationError("操作无效")
        policy, _ = RPATool.objects.select_for_update().get_or_create(
            tenant_id=user.tenant_id, code=POLICY, defaults={"name": "Lazada 菲律宾站斧绑定"})
        conf = policy.config
        if conf and (conf["agent"] != agent.pk or conf["owner"] != user.pk):
            raise PermissionDenied("请由原配置人管理此执行端。")
        conf.update(owner=user.pk, agent=agent.pk, revision=conf.get("revision", 0) + 1)
        if op != "scan":
            conf["enabled"] = op == "enable"
        conf["scan"] = op != "disable"
        if conf["scan"]:
            conf["results"] = {}
        policy.save()
        audit(user, "lazada_binding_" + op, policy)
        return success_response({"requested": True})


class Discovery(FlashView):
    authentication_classes = [StationAuthentication, *FlashView.authentication_classes]
    permission_classes = [IsRPAAgent]

    @transaction.atomic
    def post(self, request):
        user, data = request.user, request.data
        policy = get_object_or_404(RPATool.objects.select_for_update(), tenant_id=user.tenant_id,
                                   code=POLICY, status="active")
        check_device(request, policy)
        conf = policy.config
        agent = get_object_or_404(RPAAgent, user=user, tenant_id=user.tenant_id, status="active",
                                  execution_mode="production", pk=conf["agent"])
        owner = get_object_or_404(get_user_model(), pk=conf["owner"], tenant_id=user.tenant_id, is_active=True)
        if station(owner).pk != agent.pk:
            raise PermissionDenied
        now = timezone.now()
        conf["heartbeat"] = now.timestamp()
        results = conf.setdefault("results", {})
        stores = scope(owner)
        if data.get("op") == "poll":
            if data.get("rescan") is True and isinstance(getattr(request, "successful_authenticator", None), StationAuthentication):
                conf["scan"] = True
            jobs = []
            conf["revision"] += 1
            pending = set(RPATask.objects.filter(
                tenant_id=user.tenant_id, task_type="lazada_flash_preview", business_type="lazada_store",
                execution_mode="dry_run", status="pending", payload__binding__agent=agent.pk,
                created_at__gt=now-timedelta(minutes=5)).values_list("business_id", flat=True))
            for store in stores.order_by("code"):
                last = results.get(str(store.pk), {})
                due = last.get("checked", 0) < (now - timedelta(days=1)).timestamp()
                preview = str(store.pk) in pending
                if conf.get("scan") or (conf.get("enabled") and (due or preview or last.get("state") == "unauthorized")):
                    if authorized(store):
                        jobs.append(dict(id=store.pk, code=store.code, preview=bool(preview and conf.get("enabled"))))
                    else:
                        results[str(store.pk)] = dict(state="unauthorized", checked=now.timestamp())
            conf["scan"] = False
            conf["pending"] = [s["id"] for s in jobs]
            conf["issued"] = now.timestamp()
            policy.save()
            return success_response(dict(stores=jobs, revision=conf["revision"], enabled=bool(conf.get("enabled"))))
        pk = data.get("id")
        if (data.get("op") != "report" or data.get("revision") != conf["revision"]
                or type(pk) is not int or pk not in conf.get("pending", [])
                or conf["issued"] < now.timestamp() - 600):
            raise PermissionDenied
        store = get_object_or_404(stores.select_for_update(), pk=pk)
        code = f"lazada-flash-{pk}"
        other = tools(user.tenant_id).select_for_update()
        tool = other.filter(code=code).first()
        auth = authorized(store)
        state = identity(store, auth, data, tool.config if tool else None)
        if state == "verified":
            if tool and (tool.status != "active" or tool.config.get("agent_id") != agent.pk):
                state = "conflict"
            elif any(t.config.get("mall") == data["mall"] or t.config.get("shop") == data["shop"]
                     for t in other.exclude(code=code)):
                state = "conflict"
            elif not tool and conf.get("enabled"):
                tool = RPATool.objects.create(tenant_id=user.tenant_id, code=code, name="Lazada " + store.code,
                    config=dict(agent_id=agent.pk, shop=data["shop"], mall=data["mall"], seller=auth.platform_store_id))
                audit(owner, "lazada_auto_bind", store, {"agent": agent.pk})
            elif not tool:
                state = "matched"
        results[str(pk)] = dict(state=state, checked=now.timestamp())
        conf["pending"].remove(pk)
        policy.save()
        return success_response({"state": state})
