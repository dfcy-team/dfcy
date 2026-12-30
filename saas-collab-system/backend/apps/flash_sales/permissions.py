from rest_framework.exceptions import PermissionDenied

from apps.masterdata.models import StoreMaster
from apps.permissions.services import check_user_permission, get_permission_data_scopes


PREFIX = "marketing.flash_sales."


def is_notification_admin(user):
    from apps.permissions.role_catalog import user_is_tenant_administrator
    return bool(user and user.is_active and user.tenant_id and user.user_type == "internal"
                and (user.is_superuser or user_is_tenant_administrator(user)))


def require_notification_admin(user):
    if not is_notification_admin(user):
        raise PermissionDenied("飞书通知设置仅限平台超级管理员或本租户管理员修改。")


def visible_stores(user, action="view"):
    code = PREFIX + action
    if not (user and user.is_active and user.tenant_id and user.user_type == "internal"
            and check_user_permission(user, code)):
        raise PermissionDenied("没有此闪购操作权限。")
    queryset = StoreMaster.objects.filter(tenant_id=user.tenant_id, platform__tenant_id=user.tenant_id, platform__platform_type="shopee")
    scopes = get_permission_data_scopes(user, code, resource_code="marketing.flash_sales")
    if any(scope["scope_type"] == "all" for scope in scopes):
        return queryset
    return _shopee_scope(queryset, scopes)


def _shopee_scope(rows, scopes):
    from django.db.models import Q
    from apps.permissions.models import DataScope

    allowed = Q(pk__in=[])
    for scope in scopes:
        config = scope.get("config")
        if (scope["scope_type"] != "custom" or not isinstance(config, dict)
                or set(config) - DataScope.BUSINESS_SCOPE_KEYS):
            continue
        # Other master-data dimensions never grant stores. Keep each role's platform constraint local.
        ids = config.get("store_ids")
        if not isinstance(ids, list):
            continue
        rule = Q(pk__in=[v for v in ids if type(v) is int and v > 0])
        if "platform_ids" in config:
            platforms = config["platform_ids"]
            if not isinstance(platforms, list):
                continue
            rule &= Q(platform_id__in=[v for v in platforms if type(v) is int and v > 0])
        allowed |= rule
    return rows.filter(allowed)


def require_stores(user, ids, action):
    if not isinstance(ids, list) or not ids or any(type(value) is not int or value < 1 for value in ids):
        raise PermissionDenied("请选择有效店铺。")
    rows = list(visible_stores(user, action).filter(pk__in=ids).select_related("platform", "operator"))
    if len(rows) != len(set(ids)):
        raise PermissionDenied("所选店铺超出当前租户或操作范围。")
    return rows


def require_global(user):
    visible_stores(user, "notifications")
    scopes = get_permission_data_scopes(user, PREFIX + "notifications", resource_code="marketing.flash_sales")
    if not any(scope["scope_type"] == "all" for scope in scopes):
        raise PermissionDenied("全局兜底设置需要全租户通知管理范围。")


ACTIVITY_MENU = "menu.marketing.platform_campaigns.view"
ACTIVITY_KINDS = {"flash": ("shopee", "lazada"), "discount": ("shopee", "tiktok", "lazada", "ozon", "wildberries")}


def _activity_user(user):
    from apps.common.module_gate import is_module_enabled
    from apps.permissions.services import get_user_permission_codes
    if (not user or not user.is_authenticated or not user.is_active or user.user_type != "internal"
            or not user.tenant_id or not user.tenant or user.tenant.status != "active"
            or not is_module_enabled("marketing") or
            (not user.is_superuser and ACTIVITY_MENU not in get_user_permission_codes(user, permission_type="menu"))):
        raise PermissionDenied("当前账号无平台活动访问权限。")


def _activity_rows(user, kind):
    # Both existing activity resources support ALL or an explicit set of store IDs.
    # Never infer an activity entitlement from an ad, a warehouse or a generic platform grant.
    from django.db.models import Q
    code = "marketing.flash_sales.view" if kind == "flash" else "marketing.discounts.view"
    rows = StoreMaster.objects.filter(tenant_id=user.tenant_id, platform__tenant_id=user.tenant_id,
                                     platform__platform_type__in=ACTIVITY_KINDS[kind])
    if not check_user_permission(user, code):
        return rows.none()
    ids = set()
    scopes = get_permission_data_scopes(user, code, resource_code=code.rsplit(".", 1)[0])
    for item in scopes:
        if item["scope_type"] == "all":
            break
        config = item.get("config") or {}
        if item["scope_type"] == "custom" and isinstance(config, dict) and set(config) == {"store_ids"}:
            values = config["store_ids"]
            if isinstance(values, list):
                ids.update(v for v in values if type(v) is int and v > 0)
    else:
        if kind == "flash":
            shopee = _shopee_scope(rows.filter(platform__platform_type="shopee"), scopes)
            rows = rows.filter(Q(pk__in=ids) | Q(pk__in=shopee.order_by().values("pk")))
        else:
            rows = rows.filter(pk__in=ids)
    if kind == "flash":
        rows = rows.filter(Q(platform__platform_type="shopee") | Q(status="active"))
    return rows


def activity_access(user):
    _activity_user(user)
    return {kind: sorted(set(_activity_rows(user, kind).order_by().values_list(
        "platform__platform_type", flat=True).distinct())) for kind in ACTIVITY_KINDS}


def require_activity(user, platform, kind):
    _activity_user(user)
    if (platform not in ACTIVITY_KINDS.get(kind, ()) or
            not _activity_rows(user, kind).filter(platform__platform_type=platform).exists()):
        raise PermissionDenied("当前账号没有此平台活动的店铺查看权限。")
