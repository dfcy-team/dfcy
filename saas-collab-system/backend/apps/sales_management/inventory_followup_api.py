from django.utils import timezone
from django.db import transaction
from rest_framework.exceptions import ValidationError, NotFound
from rest_framework.permissions import BasePermission
from rest_framework.views import APIView
from rest_framework.exceptions import NotFound

from apps.accounts.models import CustomUser
from apps.commerce.models import InventorySnapshot
from apps.integrations.models import SyncRun
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.models import DataScope, Permission
from apps.permissions.services import get_permission_data_scopes, get_user_permission_codes
from apps.accounts.models import CustomUser
from apps.sales_management.inventory_followup_models import InventoryFollowup
from apps.sales_management.scopes import filter_inventory_queryset
from apps.common.responses import success_response

WRITE_PERMISSION = "inventory.followup.manage"
MENU_PERMISSION = "menu.sales_management.inventory_workbench.view"


class InventoryWorkbenchMenuPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_active
                    and user.user_type == CustomUser.UserType.INTERNAL
                    and (user.is_superuser or MENU_PERMISSION in get_user_permission_codes(
                        user, Permission.PermissionType.MENU)))


def _visible(request):
    run_ids = SyncRun.objects.filter(tenant=request.user.tenant,
        sync_job__integration_config__platform="jifeng_wms",
        sync_job__resource_type="inventory_snapshot").values_list("pk", flat=True)
    return filter_inventory_queryset(request.user, "sales_management.view",
        InventorySnapshot.objects.filter(tenant=request.user.tenant, source_run_id__in=run_ids),
        getattr(request, "_permission_resolution_cache", None))


def _scope(request, site, warehouse=None):
    scopes = get_permission_data_scopes(request.user, "sales_management.view",
        cache=getattr(request, "_permission_resolution_cache", None), resource_code="commerce.inventory")
    write_scopes = get_permission_data_scopes(request.user, WRITE_PERMISSION,
        cache=getattr(request, "_permission_resolution_cache", None), resource_code="commerce.inventory")
    has_all = getattr(request.user, "is_superuser", False) or (
        any(s["scope_type"] == DataScope.ScopeType.ALL for s in scopes)
        and any(s["scope_type"] == DataScope.ScopeType.ALL for s in write_scopes))
    if warehouse is None and not has_all:
        raise ValidationError({"warehouse_id": "当前数据范围仅允许登记到具体可见仓库。"})
    rows = filter_inventory_queryset(request.user, WRITE_PERMISSION, _visible(request)).filter(site_code=site)
    if warehouse is not None:
        rows = rows.filter(warehouse_id=warehouse)
    if not rows.exists():
        raise ValidationError({"site_code": "国家/仓库不在当前库存数据范围内。"})


def _serialize(item):
    return {"id": item.pk, "title": item.title, "status": item.status,
        "assignee": {"id": item.assignee_id, "username": item.assignee.get_username()},
        "site_code": item.site_code, "warehouse_id": item.warehouse_id,
        "reference_no": item.reference_no, "note": item.note, "events": item.events,
        "created_at": item.created_at, "updated_at": item.updated_at}


class InventoryFollowups(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"
    write_permission_code = WRITE_PERMISSION

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [InventoryWorkbenchMenuPermission()]
        return [DeclaredApplicationPermission()]

    def get(self, request):
        from .inventory_dashboard_access import resolve_inventory_access, visible_followups
        actor, _ = resolve_inventory_access(request.user)
        qs = visible_followups(actor, InventoryFollowup.objects.all())
        try:
            limit = min(100, max(1, int(request.query_params.get("limit", 50))))
            offset = max(0, int(request.query_params.get("offset", 0)))
        except (TypeError, ValueError):
            raise ValidationError({"limit": "limit/offset 必须为整数。"}) from None
        total = qs.count()
        items = list(qs.select_related("assignee")[offset:offset + limit])
        return success_response({"count": total, "limit": limit, "offset": offset, "results": [_serialize(i) for i in items]})

    def post(self, request):
        data = request.data
        title = str(data.get("title", "")).strip()
        site = str(data.get("site_code", "")).strip()
        if not title or len(title) > 200 or not site:
            raise ValidationError({"title": "标题和国家代码必填。"})
        warehouse = data.get("warehouse_id")
        if warehouse is not None:
            try:
                warehouse = int(warehouse)
                if warehouse <= 0: raise ValueError
            except (TypeError, ValueError):
                raise ValidationError({"warehouse_id": "仓库 ID 必须为正整数。"}) from None
        _scope(request, site, warehouse)
        assignee_id = data.get("assignee_id") or request.user.pk
        assignee = CustomUser.objects.filter(pk=assignee_id, tenant=request.user.tenant, is_active=True).first()
        if not assignee:
            raise ValidationError({"assignee_id": "负责人必须是当前租户的有效用户。"})
        item = InventoryFollowup.objects.create(tenant=request.user.tenant, title=title, site_code=site,
            warehouse_id=warehouse, assignee=assignee, created_by=request.user,
            reference_no=str(data.get("reference_no", ""))[:100], note=str(data.get("note", "")),
            events=[{"at": timezone.now().isoformat(), "by": request.user.pk, "action": "created", "status": "pending"}])
        return success_response(_serialize(item), status=201)


class InventoryFollowupDetail(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"
    write_permission_code = WRITE_PERMISSION

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [InventoryWorkbenchMenuPermission()]
        return [DeclaredApplicationPermission()]

    @transaction.atomic
    def patch(self, request, pk):
        item = InventoryFollowup.objects.select_for_update().filter(pk=pk, tenant=request.user.tenant).select_related("assignee").first()
        if not item: raise NotFound()
        _scope(request, item.site_code, item.warehouse_id)
        data = request.data
        changed = []
        if "status" in data:
            if data["status"] not in InventoryFollowup.Status.values:
                raise ValidationError({"status": "状态值无效。"})
            if item.status != data["status"]:
                changed.append({"action": "status", "from": item.status, "to": data["status"]})
                item.status = data["status"]
        if "assignee_id" in data:
            assignee = CustomUser.objects.filter(pk=data["assignee_id"], tenant=request.user.tenant, is_active=True).first()
            if not assignee: raise ValidationError({"assignee_id": "负责人必须是当前租户的有效用户。"})
            if assignee.pk != item.assignee_id:
                changed.append({"action": "assignee", "from": item.assignee_id, "to": assignee.pk})
                item.assignee = assignee
        for key in ("note", "reference_no"):
            if key in data:
                value = str(data[key])
                limit = 100 if key == "reference_no" else 4000
                if len(value) > limit: raise ValidationError({key: f"最多 {limit} 个字符。"})
                before = getattr(item, key)
                if before != value:
                    changed.append({"action": key, "from": before, "to": value})
                    setattr(item, key, value)
        if changed:
            item.events = [*item.events, *[dict(event, at=timezone.now().isoformat(), by=request.user.pk) for event in changed]]
        item.save()
        return success_response(_serialize(item))
