from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import get_permission_data_scopes
from . import integration_v1 as api
from .agent_v2 import maintain, preview_granted
from .device_services import legacy_identity
from .dispatch import version
from .internal_scope import filter_rpa_devices, filter_rpa_tasks
from .internal_views import RPAReleasePermission, _audit
from .models import (RPAAction, RPAAgent, RPAAgentGrant, RPADispatchPolicy, RPAModule,
                     RPAStoreBinding, RPATask)
from .stability_services import release_account_lock


class Management(APIView):
    permission_classes = [DeclaredApplicationPermission, RPAReleasePermission]

    def handle_exception(self, exc):
        if isinstance(exc, api.IntegrationError):
            exc = ValidationError(exc.code)
        return super().handle_exception(exc)

    def devices(self, request, code):
        return filter_rpa_devices(request.user, RPAAgent.objects.filter(
            tenant=request.user.tenant, execution_mode="production"), code)


class ModuleView(Management):
    read_permission_code = "rpa.modules.view"
    write_permission_code = "rpa.modules.manage"

    def allowed(self, request, code):
        if not any(s["scope_type"] == "all" for s in get_permission_data_scopes(request.user, code)):
            raise PermissionDenied()

    def action_code(self, request):
        code = request.query_params.get("action", api.ACTION)
        api.require(code in (api.ACTION, api.LIVE))
        return code

    def get(self, request):
        self.allowed(request, self.read_permission_code)
        code = self.action_code(request)
        action = RPAAction.objects.filter(module__tenant=request.user.tenant, module__code=api.MODULE,
                                          code=code).first()
        agents = self.devices(request, self.read_permission_code).filter(status="active")
        grants = RPAAgentGrant.objects.filter(action=action, enabled=True).values_list("agent_id", flat=True)
        return success_response(dict(action_id=action.pk if action else None,
            version=action.version if action else 0, enabled=bool(action and action.enabled and action.module.enabled),
            queued=RPATask.objects.filter(tenant=request.user.tenant, protocol_version=2, task_type=code,
                status__in=["pending","retrying"]).count(),
            devices=[dict(id=a.pk, name=a.name, granted=a.pk in grants,
                capable=code in (a.capabilities or []) and version(a.client_version) >= ((2,1,0) if code == api.LIVE else (2,0,0)),
                stores=list(a.rpastorebinding_set.filter(status="verified", takeover=True).values_list(
                    "store_id", flat=True))) for a in agents],
            policies=list(RPADispatchPolicy.objects.filter(action=action).values(
                "scope_key","mode","target_agent_id","version"))))

    @transaction.atomic
    def patch(self, request):
        self.allowed(request, self.write_permission_code)
        data = request.data
        api.exact(data, "enabled version agents")
        api.require(type(data["enabled"]) is bool and type(data["agents"]) is list
                    and all(type(pk) is int for pk in data["agents"]))
        module, _ = RPAModule.objects.get_or_create(tenant=request.user.tenant, code=api.MODULE,
                                                    defaults={"owner_id":request.user.pk})
        code = self.action_code(request)
        defaults = {"min_version": "2.1.0", "risk": "live"} if code == api.LIVE else {}
        action, created = RPAAction.objects.select_for_update().get_or_create(module=module, code=code, defaults=defaults)
        old = 0 if created else action.version
        api.require(data["version"] == old, "DUPLICATE_CONFLICT")
        agents = self.devices(request, self.write_permission_code).select_for_update().filter(pk__in=data["agents"])
        api.require(agents.count() == len(data["agents"]), "FORBIDDEN")
        for agent in agents:
            api.require(agent.status == "active" and not agent.revoked_at and code in (agent.capabilities or [])
                        and version(agent.client_version) >= version(action.min_version))
        for grant in action.rpaagentgrant_set.filter(enabled=True).exclude(agent_id__in=data["agents"]):
            grant.enabled = False
            grant.version += 1
            grant.save()
        for agent in agents:
            grant,_ = RPAAgentGrant.objects.get_or_create(action=action, agent=agent,
                defaults={"granted_by_id":request.user.pk})
            if not grant.enabled:
                grant.enabled, grant.granted_by_id = True, request.user.pk
                grant.version += 1
                grant.save()
        action.enabled = data["enabled"]
        action.version = old+1
        if code == api.ACTION:
            module.enabled = action.enabled
            module.version = action.version
            module.save()
        else:
            api.require(module.enabled or not action.enabled, "MODULE_PAUSED")
        action.save()
        _audit(request, "live.grants" if code == api.LIVE else "preview.grants", "RPAAction", action.pk, dict(data, version=action.version))
        return success_response({"version":action.version})


class PolicyView(ModuleView):
    write_permission_code = "rpa.dispatch.manage"

    @transaction.atomic
    def patch(self, request, action_id):
        self.allowed(request, self.write_permission_code)
        action = get_object_or_404(RPAAction.objects.select_for_update(), pk=action_id,
            module__tenant=request.user.tenant, module__code=api.MODULE, code=self.action_code(request))
        d = request.data
        api.exact(d,"scope_key mode target_agent_id version")
        key, mode = d["scope_key"], d["mode"]
        api.require(mode in ("auto","specified","preferred") and isinstance(key,str))
        bindings = RPAStoreBinding.objects.filter(agent__tenant=request.user.tenant, status="verified", takeover=True)
        if key != "default":
            api.require(key.startswith("store/") and api.ident(key[6:]))
            bindings = bindings.filter(store_id=key[6:])
            api.require(bindings.exists(), "NO_BINDING")
        target = None
        if mode != "auto":
            target = get_object_or_404(self.devices(request, self.write_permission_code),
                pk=d["target_agent_id"], status="active", revoked_at=None,
                rpaagentgrant__action=action, rpaagentgrant__enabled=True)
            api.require(bindings.filter(agent=target).exists() and action.code in (target.capabilities or [])
                        and version(target.client_version) >= version(action.min_version),"NO_BINDING")
        p, created = RPADispatchPolicy.objects.get_or_create(action=action, scope_key=key)
        api.require((0 if created else p.version) == d["version"], "DUPLICATE_CONFLICT")
        p.mode, p.target_agent, p.version = mode, target, d["version"]+1
        p.save()
        _audit(request,"live.policy" if action.code == api.LIVE else "preview.policy","RPADispatchPolicy",p.pk,dict(d,version=p.version))
        return success_response({"version":p.version})

    def get(self, request, action_id):
        data = super().get(request).data["data"]
        api.require(data["action_id"] == action_id, "FORBIDDEN")
        return success_response(data["policies"])


class PairView(Management):
    write_permission_code = "rpa.devices.manage"

    @transaction.atomic
    def post(self, request, device_id):
        agent = get_object_or_404(self.devices(request,self.write_permission_code), pk=device_id,status="active")
        api.exact(request.data,"op")
        result = maintain(agent, request.user, request.data["op"])
        _audit(request,"device."+request.data["op"],"RPAAgent",agent.pk,{})
        response = success_response(result)
        response["Cache-Control"] = "no-store"
        return response


class ResolveView(Management):
    write_permission_code = "rpa.tasks.manage"

    @transaction.atomic
    def post(self, request, task_id):
        qs = RPATask.objects.select_for_update().filter(tenant=request.user.tenant, protocol_version=2)
        t = get_object_or_404(filter_rpa_tasks(request.user,qs,self.write_permission_code),pk=task_id)
        d = request.data
        api.exact(d,"attempt_no unexecuted cleaned reason")
        api.require(t.task_type == api.ACTION and t.status == "manual_required" and d["unexecuted"] is True and d["cleaned"] is True
                    and type(d["reason"]) is str and 0 < len(d["reason"].strip()) <= 300)
        a = t.attempts.select_for_update().order_by("-attempt_no").first()
        api.require(a and a.attempt_no == d["attempt_no"] and not a.receipt_id and not t.cancel_requested
                    and t.deadline > timezone.now() and api.opened(t.action), "RESULT_UNKNOWN")
        api.authorize(t.origin,t.payload,"resume")
        a.finished_at = timezone.now()
        a.save()
        release_account_lock(t)
        t.status, t.wait_reason, t.claimed_by = "retrying", "", None
        t.retry_count += 1
        t.manual_reason = d["reason"].strip()
        t.save()
        _audit(request,"preview.resolve","RPATask",t.pk,{"attempt_no":a.attempt_no})
        return success_response({"status":t.status})


class BindingView(Management):
    read_permission_code = write_permission_code = "rpa.bindings.manage"

    def bindings(self, request, device_id, store_id=None):
        devices = self.devices(request, self.read_permission_code)
        if store_id is not None:
            devices = devices.select_for_update()
        agent = get_object_or_404(devices, pk=device_id)
        scopes = get_permission_data_scopes(request.user, self.read_permission_code)
        rows = RPAStoreBinding.objects.filter(agent=agent)
        if not any(s["scope_type"] == "all" for s in scopes):
            ids = [str(i) for s in scopes if s["scope_type"] == "custom"
                   and device_id in (s.get("config") or {}).get("rpa_device_ids", [])
                   for i in (s.get("config") or {}).get("store_ids", []) if type(i) is int]
            if store_id is not None and store_id not in ids:
                raise PermissionDenied()
            rows = rows.filter(store_id__in=ids)
        return agent, rows

    def get(self, request, device_id):
        return success_response({"bindings":list(self.bindings(request,device_id)[1].values(
            "store_id","status","version","verified_at","takeover"))})

    @transaction.atomic
    def post(self, request, device_id):
        d = request.data
        api.exact(d,"store_id version op")
        store, op = d["store_id"], d["op"]
        api.require(isinstance(store, str) and store.isascii() and store.isdigit()
                    and not store.startswith("0") and len(store) <= 18 and type(d["version"]) is int)
        api.require(op in ("takeover", "release", "recheck", "revoke"))
        agent, rows = self.bindings(request, device_id, store)
        b = rows.select_for_update().filter(store_id=store).first()
        api.require((b.version if b else 0) == d["version"], "DUPLICATE_CONFLICT")
        api.require(not RPATask.objects.filter(
            Q(store_id=store) | Q(business_type="lazada_store", business_id=store), tenant=agent.tenant,
            status__in=(["claimed","running","manual_required"] if op == "recheck" else
                        ["claimed","running","manual_required","pending","retrying"]),
            task_type__in=[api.ACTION, api.LIVE, "lazada_flash_execute"]).exists(), "ACCOUNT_LOCKED")
        if op == "takeover":
            api.require(agent.status == "active" and not agent.revoked_at and agent.identity_version
                        and agent.device_digest and api.ACTION in (agent.capabilities or []), "FORBIDDEN")
            api.require(preview_granted(agent), "FORBIDDEN")
            identity = legacy_identity(agent, store, b)
            api.require(identity, "NO_BINDING")
            mall, seller = identity
            api.require(not agent.rpastorebinding_set.exclude(store_id=store).filter(environment_ref=mall).exists(),
                        "DUPLICATE_CONFLICT")
            if not b:
                b = RPAStoreBinding(agent=agent, store_id=store, environment_ref=mall, seller_ref=seller, version=0)
            api.require(not b.takeover and b.platform == "lazada" and
                        (b.environment_ref, b.seller_ref) == identity, "DUPLICATE_CONFLICT")
            b.takeover = True
        else:
            api.require(b, "NO_BINDING")
            if op in ("release", "revoke"):
                b.takeover = False
        b.status = "pending" if op in ("takeover", "recheck") else "revoked"
        b.version += 1
        b.verified_at = None
        b.history.append(dict(op=op, status=b.status, at=timezone.now().isoformat()))
        b.save()
        result = dict(store_id=store, version=b.version, status=b.status, takeover=b.takeover)
        _audit(request, "binding."+op, "RPAStoreBinding", b.pk, dict(result, device_id=device_id))
        return success_response(result)
