from django.core.exceptions import ObjectDoesNotExist, ValidationError as ModelValidationError
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.audit.services import write_operation_log
from apps.common.responses import error_response
from apps.integrations.models import MarketplaceStoreAuthorization
from apps.masterdata.models import StoreMaster
from apps.permissions.services import check_user_permission, get_permission_data_scopes


PREFIX = "marketing.flash_sales."


def visible_stores(user, action="view"):
    code = PREFIX + action
    if not (user and user.is_active and user.tenant_id and user.user_type == "internal"
            and check_user_permission(user, code)):
        raise PermissionDenied("没有此闪购操作权限。")
    queryset = StoreMaster.objects.filter(tenant_id=user.tenant_id)
    scopes = get_permission_data_scopes(user, code, resource_code="marketing.flash_sales")
    if any(scope["scope_type"] == "all" for scope in scopes):
        return queryset
    ids = set()
    for scope in scopes:
        config = scope.get("config") or {}
        if scope["scope_type"] != "custom" or set(config) - {"store_ids"}:
            continue
        values = config.get("store_ids", [])
        if isinstance(values, list):
            ids.update(value for value in values if type(value) is int and value > 0)
    return queryset.filter(pk__in=ids)


def authorized_stores(stores, tenant_id):
    valid = MarketplaceStoreAuthorization.objects.filter(
        tenant_id=tenant_id, platform="lazada", status="active", revoked_at__isnull=True,
        integration_config__tenant_id=tenant_id, integration_config__status="verified",
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    return stores.filter(pk__in=valid.values("store_id"))


def audit(user, action, record, detail=None):
    write_operation_log(tenant=user.tenant, user=user, module="marketing", action=action,
                        object_type="flash_sales", object_id=str(record.pk), after_data=detail or {})


class FlashView(APIView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method in {"POST", "PUT", "DELETE"} and not isinstance(request.data, dict):
            raise ValidationError("请提交有效的表单对象。")

    def handle_exception(self, exc):
        if isinstance(exc, ObjectDoesNotExist):
            return error_response("NOT_FOUND", "当前租户下的记录不存在。", status=404)
        if isinstance(exc, ModelValidationError):
            return error_response("VALIDATION_ERROR", "字段格式无效，请刷新后重试。", status=400)
        return super().handle_exception(exc)
