from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission

from apps.masterdata.models import StoreMaster
from apps.permissions.services import check_user_permission, get_permission_data_scopes

PLATFORMS = {"shopee", "tiktok", "lazada"}


class DiscountViewPermission(BasePermission):
    permission_code = "marketing.discounts.view"

    def has_permission(self, request, view):
        return check_user_permission(request.user, self.permission_code)


class DiscountMutationPermission(BasePermission):
    # The service also validates the exact operation's store scope; this OR is only the entry gate.
    permission_codes = ("marketing.discounts.sync", "marketing.discounts.execute")

    def has_permission(self, request, view):
        return any(check_user_permission(request.user, code) for code in self.permission_codes)


def stores_for(user, platform, action="view"):
    if platform not in PLATFORMS:
        raise PermissionDenied("平台无效。")
    code = f"marketing.discounts.{action}"
    if not (user and user.is_active and user.tenant_id and user.user_type == "internal"
            and check_user_permission(user, code)):
        raise PermissionDenied("没有此折扣操作权限。")
    rows = StoreMaster.objects.filter(tenant_id=user.tenant_id, platform__platform_type=platform)
    scopes = get_permission_data_scopes(user, code, resource_code="marketing.discounts")
    if any(s["scope_type"] == "all" for s in scopes):
        return rows
    ids = set()
    for scope in scopes:
        config = scope.get("config") or {}
        values = config.get("store_ids", [])
        if scope["scope_type"] == "custom" and not set(config) - {"store_ids"} and isinstance(values, list):
            ids.update(v for v in values if type(v) is int and v > 0)
    return rows.filter(pk__in=ids)


def require_stores(user, platform, ids, action="view"):
    if not isinstance(ids, list) or not ids or len(ids) > 20 or any(type(v) is not int for v in ids):
        raise PermissionDenied("每次请选择1至20家有效店铺。")
    rows = list(stores_for(user, platform, action).filter(pk__in=ids).select_related("platform"))
    if len(rows) != len(set(ids)):
        raise PermissionDenied("店铺超出当前租户、平台或操作范围。")
    return rows
