"""Dedicated preview device transport. Legacy station credentials are never accepted."""
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.common.responses import success_response, error_response
from . import dispatch, integration_v1 as api
from .device_services import source_current
from .models import RPAAgent, RPAAgentGrant, RPADevicePairing, RPAStoreBinding, RPATask


def preview_granted(agent):
    grant = RPAAgentGrant.objects.select_related("action__module").filter(agent=agent, enabled=True,
        action__module__tenant_id=agent.tenant_id, action__module__code=api.MODULE,
        action__code=api.ACTION).first()
    return (grant and api.opened(grant.action)
            and dispatch.version(agent.client_version) >= dispatch.version(grant.action.min_version))


def idle(agent):
    api.require(not RPATask.objects.filter(claimed_by=agent, status__in=dispatch.ACTIVE).exists(), "ACCOUNT_LOCKED")


@transaction.atomic
def maintain(agent, actor, op):
    agent = RPAAgent.objects.select_for_update().get(pk=agent.pk, tenant_id=actor.tenant_id,
                                                      execution_mode="production")
    api.require(op in ("issue", "disable", "cancel"))
    now = timezone.now()
    RPADevicePairing.objects.filter(agent=agent, consumed_at=None, revoked_at=None).update(revoked_at=now)
    if op != "cancel":
        idle(agent)
    if op == "issue":
        code = secrets.token_urlsafe(24)
        RPADevicePairing.objects.create(agent=agent, issued_by_id=actor.pk, digest=dispatch.digest(code),
                                        expires_at=now+timedelta(minutes=10))
        return {"code": code}
    if op == "disable":
        agent.identity_version += 1
        agent.revoked_at, agent.device_digest, agent.last_heartbeat_at = now, "", None
        agent.save()
    return {}


@transaction.atomic
def consume(code):
    api.require(api.get_module_status("rpa") == "enabled", "MODULE_PAUSED")
    api.require(type(code) is str and len(code) == 32, "FORBIDDEN")
    qs = RPADevicePairing.objects.filter(digest=dispatch.digest(code), consumed_at=None, revoked_at=None)
    agent = RPAAgent.objects.select_for_update().filter(pk=qs.values("agent_id")[:1],
        status="active", execution_mode="production").first()
    api.require(agent, "FORBIDDEN")
    pair = qs.select_for_update().filter(expires_at__gt=timezone.now()).first()
    api.require(pair, "FORBIDDEN")
    idle(agent)
    pair.consumed_at = timezone.now()
    pair.save()
    raw = f"{agent.pk}.{secrets.token_urlsafe(32)}"
    agent.identity_version += 1
    agent.device_digest = dispatch.digest(raw)
    agent.last_heartbeat_at = agent.revoked_at = None
    agent.capabilities = []
    agent.save()
    RPAStoreBinding.objects.filter(agent=agent).update(status="pending", verified_at=None)
    return {"credential": raw, "protocol_version": 2}


def authenticate(request):
    match = re.fullmatch(r"RPA2 ([1-9][0-9]{0,17})\.([A-Za-z0-9_-]{43})", request.headers.get("Authorization",""))
    api.require(match, "FORBIDDEN")
    agent = RPAAgent.objects.filter(pk=match[1], status="active", execution_mode="production",
                                    revoked_at=None).first()
    api.require(agent and secrets.compare_digest(agent.device_digest, dispatch.digest(match[0][5:])), "FORBIDDEN")
    return agent


class PairLimit(AnonRateThrottle):
    rate = "12/min"
    scope = "rpa_v2_pair"


class DeviceAPI(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    op = ""

    def post(self, request, attempt_id=None):
        try:
            data = request.data
            api.require(type(data) is dict and data.get("protocol_version") == 2, "UNSUPPORTED_VERSION")
            if self.op == "pair":
                result = consume(data.get("code"))
            else:
                agent = authenticate(request)
                result = self.execute(agent, data, attempt_id)
            if result and "error" in result:
                raise api.IntegrationError(result["error"])
            response = success_response(result)
            response["Cache-Control"] = "no-store"
            return response
        except api.IntegrationError as exc:
            status = {"FORBIDDEN":403, "INVALID_PAYLOAD":400, "ADAPTER_UNAVAILABLE":503,
                      "DELIVERY_PENDING":503}.get(exc.code,409)
            return error_response(exc.code, "设备请求未完成", status=status)

    def execute(self, agent, data, attempt_id):
        if self.op == "heartbeat":
            v = data.get("client_version")
            api.require(type(v) is str and dispatch.version(v) and data.get("capabilities") in ([api.ACTION], [api.ACTION, api.LIVE]))
            count = RPAAgent.objects.filter(pk=agent.pk, identity_version=agent.identity_version,
                revoked_at=None).update(client_version=v, capabilities=data["capabilities"], last_heartbeat_at=timezone.now())
            api.require(count, "FORBIDDEN")
            agent.client_version = v
            rows = RPAStoreBinding.objects.filter(agent=agent, status="pending",
                environment_ref__isnull=False, takeover=True).exclude(seller_ref="")
            return {"protocol_version": 2, "heartbeat_seconds":30,
                    "pending":[dict(store_id=b.store_id, environment_ref=b.environment_ref)
                               for b in rows.select_related("agent") if source_current(b)]
                    if preview_granted(agent) else []}
        if self.op == "discovery":
            return discover(agent, data)
        if self.op == "claim":
            return {"task": dispatch.claim(agent=agent, request_id=data.get("request_id"))}
        kw = dict(agent=agent, attempt_id=attempt_id, generation=data.get("generation"))
        if self.op == "query":
            return dispatch.live_query(**kw, op=data.get("op"), activity_id=data.get("activity_id"))
        if self.op == "finish":
            return dispatch.finish(**kw, result=data.get("result"))
        if self.op == "events":
            api.require(isinstance(data.get("event"),dict))
            return dispatch.heartbeat(**kw, event=data["event"])
        return dispatch.heartbeat(**kw)


@transaction.atomic
def discover(agent, data):
    api.require(api.get_module_status("rpa") == "enabled", "MODULE_PAUSED")
    current = RPAAgent.objects.select_for_update().get(pk=agent.pk)
    api.require(current.identity_version == agent.identity_version, "FORBIDDEN")
    api.require(all(isinstance(data.get(k), str) and data[k] for k in ("store_id","environment_ref","seller_ref")))
    b = RPAStoreBinding.objects.select_for_update().filter(agent=agent, store_id=data["store_id"],
        takeover=True, status__in=["pending","verified"]).first()
    api.require(b and preview_granted(current), "FORBIDDEN")
    ok = source_current(b) and (b.environment_ref, b.seller_ref) == (data["environment_ref"], data["seller_ref"])
    if not ok or b.status != "verified":
        b.version += 1
        b.status = "verified" if ok else "conflict"
        b.history.append(dict(status=b.status, at=timezone.now().isoformat()))
    b.verified_at = timezone.now() if ok else None
    b.save()
    return {"status": b.status}
