from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import get_permission_data_scopes
from . import integration_v1 as api
from .agent_v2 import maintain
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

    def get(self, request):
        self.allowed(request, self.read_permission_code)
        action = RPAAction.objects.filter(module__tenant=request.user.tenant, module__code=api.MODULE,
                                          code=api.ACTION).first()
        agents = self.devices(request, self.read_permission_code).filter(status="active")
        grants = RPAAgentGrant.objects.filter(action=action, enabled=True).values_list("agent_id", flat=True)
        return success_response(dict(action_id=action.pk if action else None,
            version=action.version if action else 0, enabled=bool(action and action.enabled and action.module.enabled),
            queued=RPATask.objects.filter(tenant=request.user.tenant, protocol_version=2,
                status__in=["pending","retrying"]).count(),
            devices=[dict(id=a.pk, name=a.name, granted=a.pk in grants,
                capable=api.ACTION in a.capabilities and version(a.client_version) >= (2,0,0),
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
        action, created = RPAAction.objects.select_for_update().get_or_create(module=module, code=api.ACTION)
        old = 0 if created else action.version
        api.require(data["version"] == old, "DUPLICATE_CONFLICT")
        agents = self.devices(request, self.write_permission_code).select_for_update().filter(pk__in=data["agents"])
        api.require(agents.count() == len(data["agents"]), "FORBIDDEN")
        for agent in agents:
            api.require(agent.status == "active" and not agent.revoked_at and api.ACTION in agent.capabilities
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
        module.enabled = action.enabled = data["enabled"]
        module.version = action.version = old+1
        module.save()
        action.save()
        _audit(request, "preview.grants", "RPAAction", action.pk, dict(data, version=action.version))
        return success_response({"version":action.version})


class PolicyView(ModuleView):
    write_permission_code = "rpa.dispatch.manage"

    @transaction.atomic
    def patch(self, request, action_id):
        self.allowed(request, self.write_permission_code)
        action = get_object_or_404(RPAAction.objects.select_for_update(), pk=action_id,
            module__tenant=request.user.tenant, module__code=api.MODULE, code=api.ACTION)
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
            api.require(bindings.filter(agent=target).exists() and api.ACTION in target.capabilities
                        and version(target.client_version) >= version(action.min_version),"NO_BINDING")
        p, created = RPADispatchPolicy.objects.get_or_create(action=action, scope_key=key)
        api.require((0 if created else p.version) == d["version"], "DUPLICATE_CONFLICT")
        p.mode, p.target_agent, p.version = mode, target, d["version"]+1
        p.save()
        _audit(request,"preview.policy","RPADispatchPolicy",p.pk,dict(d,version=p.version))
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
        api.require(t.status == "manual_required" and d["unexecuted"] is True and d["cleaned"] is True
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

    def bindings(self, request, device_id):
        devices = self.devices(request, self.read_permission_code)
        agent = get_object_or_404(devices, pk=device_id)
        scopes = get_permission_data_scopes(request.user, self.read_permission_code)
        rows = RPAStoreBinding.objects.filter(agent=agent)
        if not any(s["scope_type"] == "all" for s in scopes):
            ids = [str(i) for s in scopes if s["scope_type"] == "custom"
                   and device_id in (s.get("config") or {}).get("rpa_device_ids", [])
                   for i in (s.get("config") or {}).get("store_ids", []) if type(i) is int]
            rows = rows.filter(store_id__in=ids)
        return rows

    def get(self, request, device_id):
        return success_response({"bindings":list(self.bindings(request,device_id).values(
            "store_id","status","version","verified_at","takeover"))})

    @transaction.atomic
    def post(self, request, device_id):
        d = request.data
        api.exact(d,"store_id version op")
        b = get_object_or_404(self.bindings(request,device_id).select_for_update(),store_id=d["store_id"])
        api.require(b.version == d["version"], "DUPLICATE_CONFLICT")
        api.require(d["op"] in ("recheck","revoke"))
        b.status = "pending" if d["op"] == "recheck" else "revoked"
        b.version += 1
        b.verified_at = None
        b.history.append(dict(status=b.status,at=timezone.now().isoformat()))
        b.save()
        _audit(request,"binding."+d["op"],"RPAStoreBinding",b.pk,{"version":b.version})
        return success_response({"status":b.status})
