"""Managed Hualei credentials and explicitly selected warehouse bindings."""
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from apps.common.exceptions import get_scoped_object_or_404, StateConflict
from apps.common.responses import success_response
from apps.masterdata.models import WarehouseMaster
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed
from apps.tenants.models import Tenant
from .credential_service import rotate_config_secrets
from .custody import CustodyError
from .models import PlatformIntegrationConfig, WarehouseAuthorization, SyncJob, IntegrationAuditLog
from .subject_access_service import _warehouse_provider
from .warehouse_authorization_service import bind_warehouse_authorization

GATEWAY = "http://wms.xxl-express.net/wms-main/api"
CONTRACT = "hualei.v2.4"


def validate_public_config(values):
    allowed = {"api_type", "partner_code", "api_host", "site_code"}
    if (not isinstance(values, dict) or set(values) - allowed
            or values.get("api_type") != "inventory" or values.get("api_host") != GATEWAY
            or values.get("site_code") != "RU"
            or not isinstance(values.get("partner_code"), str)
            or not 1 <= len(values["partner_code"]) <= 64
            or not values["partner_code"].isascii() or not values["partner_code"].isalnum()):
        raise ValidationError("华磊配置仅接受固定网关、俄罗斯站点和有效客户代码；密钥须通过托管入口保存。")


class HualeiAccessInput(serializers.Serializer):
    partner_code = serializers.RegexField(r"^[A-Za-z0-9]{1,64}$")
    api_key = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=4096, trim_whitespace=False)
    external_warehouse_code = serializers.RegexField(r"^[A-Za-z0-9_-]{1,64}$")
    version = serializers.IntegerField(min_value=0)
    idempotency_key = serializers.CharField(min_length=8, max_length=120)

    def validate_api_key(self, value):
        if value and not value.strip():
            raise ValidationError("密钥不能只包含空白字符。")
        return value


def access_payload(binding):
    config = binding.integration_config if binding else None
    values = config.platform_config if config else {}
    return {"partner_code": values.get("partner_code", ""), "gateway": GATEWAY,
            "warehouse_code": binding.external_warehouse_code if binding else "",
            "key_configured": bool(config and config.credential_id),
            "version": config.config_version if config else 0,
            "authorization_id": binding.pk if binding else None,
            "status": binding.validation_status if binding else "incomplete",
            "last_verified_at": binding.last_verified_at if binding else None,
            "network_enabled": bool(config and config.network_enabled),
            "execution_enabled": bool(getattr(settings, "HUALEI_WMS_ENABLED", False)),
            "message": "保存后请执行连接校验；库存同步需另行启用。"}


def _permissions(actor, warehouse, binding, *, write=False, live=False):
    permissions = ["integrations.view", "integrations.warehouse.view"]
    if write:
        permissions += ["integrations.manage", "integrations.warehouse.authorize"]
    if live:
        permissions += ["integrations.run_live_readonly"]
    for permission in permissions:
        if not check_user_permission(actor, permission) or not integration_values_allowed(
                actor, permission, platform="hualei_wms", regions=[warehouse.country_code],
                warehouse_id=warehouse.pk, environment="production",
                config_id=binding.integration_config_id if binding else None, resource_type="inventory_snapshot"):
            raise PermissionDenied("没有当前华磊仓库接入的操作权限。")


@sensitive_variables()
@transaction.atomic
def save_access(*, actor, warehouse, data):
    Tenant.objects.select_for_update().get(pk=actor.tenant_id)
    warehouse = WarehouseMaster.objects.select_for_update().select_related("service_platform").get(
        pk=warehouse.pk, tenant_id=actor.tenant_id)
    if _warehouse_provider(warehouse) != "hualei_wms" or warehouse.country_code != "RU":
        raise ValidationError("请先将俄罗斯仓库关联到华磊 WMS 仓储服务平台。")
    current = WarehouseAuthorization.objects.select_for_update().filter(
        tenant_id=actor.tenant_id, warehouse=warehouse, status="active").select_related("integration_config").first()
    if current and current.provider != "hualei_wms":
        raise StateConflict("仓库仍绑定其他服务商，请先解除原绑定。")
    config = PlatformIntegrationConfig.objects.select_for_update().get(pk=current.integration_config_id) if current else None
    if config and WarehouseAuthorization.objects.filter(integration_config=config, status="active").exclude(warehouse=warehouse).exists():
        raise StateConflict("共享配置须先拆分，不能修改其他仓库的接入。")
    if data["version"] != (config.config_version if config else 0):
        raise StateConflict("接入配置已更新，请刷新后重试。")
    if (not config or config.platform_config.get("partner_code") != data["partner_code"]) and not data.get("api_key"):
        raise ValidationError("首次配置或更换客户代码时必须填写 API 密钥。")
    if not config:
        config = PlatformIntegrationConfig.objects.create(tenant_id=actor.tenant_id, platform="hualei_wms",
            account_alias=f"HUALEI-WH-{warehouse.pk}-{uuid.uuid4().hex[:12]}", environment="production", status="draft", created_by=actor)
    values = {"api_type": "inventory", "partner_code": data["partner_code"], "api_host": GATEWAY, "site_code": "RU"}
    validate_public_config(values)
    if data.get("api_key"):
        config, _ = rotate_config_secrets(config, credentials={"secret": data["api_key"]},
            version=config.config_version, reason="维护华磊仓库接入", actor=actor,
            idempotency_key=data["idempotency_key"])
    config.platform_config = values
    config.regions = ["RU"]
    config.contract_version = CONTRACT
    config.status = "configured"
    config.network_enabled = config.sync_read_enabled = config.sync_write_enabled = False
    config.last_verified_at = None
    config.config_version += 1
    config.save()
    binding, _, _ = bind_warehouse_authorization(actor=actor, warehouse=warehouse, integration_config=config,
        external_warehouse_code=data["external_warehouse_code"], replace=bool(current),
        expected_authorization_id=current.pk if current else None)
    binding.validation_status = "pending"
    binding.last_verified_at = None
    binding.last_error_code = ""
    binding.save(update_fields=["validation_status", "last_verified_at", "last_error_code", "updated_at"])
    SyncJob.objects.filter(warehouse_authorization=binding).update(is_enabled=False, status="disabled", next_run_at=None)
    IntegrationAuditLog.objects.create(tenant_id=actor.tenant_id, integration_config=config, actor=actor,
        action="hualei_warehouse_configure", result="success", masked_detail={"warehouse_id": warehouse.pk,
        "warehouse_code": binding.external_warehouse_code, "network_called": False})
    binding.integration_config = config
    return binding


@sensitive_post_parameters("api_key")
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def access(request, pk):
    warehouse = get_scoped_object_or_404(WarehouseMaster.objects.filter(tenant_id=request.user.tenant_id)
        .select_related("service_platform"), pk=pk)
    binding = WarehouseAuthorization.objects.filter(tenant_id=request.user.tenant_id, warehouse=warehouse,
        provider="hualei_wms", status="active").select_related("integration_config").first()
    _permissions(request.user, warehouse, binding, write=request.method == "POST")
    if request.method == "POST":
        serializer = HualeiAccessInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            binding = save_access(actor=request.user, warehouse=warehouse, data=serializer.validated_data)
        except CustodyError:
            raise ValidationError("密钥托管保存失败，配置未更改。") from None
    return success_response(access_payload(binding))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def check_connection(request, pk):
    return check_connection_for_warehouse(request, pk)


def check_connection_for_warehouse(request, pk, *, authorization_id=None):
    from .hualei_wms import HualeiWmsClient
    binding = get_scoped_object_or_404(WarehouseAuthorization.objects.filter(
        tenant_id=request.user.tenant_id, warehouse_id=pk, provider="hualei_wms", status="active")
        .select_related("warehouse", "integration_config"))
    if authorization_id is not None and binding.pk != authorization_id:
        raise StateConflict("仓库授权已变化，请刷新后重新校验。")
    _permissions(request.user, binding.warehouse, binding, write=True, live=True)
    config = binding.integration_config
    version = config.config_version
    client = HualeiWmsClient(config, binding, verification_only=True)
    try:
        warehouses = client.discover_warehouses()
        if binding.external_warehouse_code not in {row["code"] for row in warehouses}:
            raise ValidationError("当前客户没有所选仓库权限。")
        inventory = client.fetch_inventory()
    except Exception:
        with transaction.atomic():
            locked = PlatformIntegrationConfig.objects.select_for_update().get(pk=config.pk)
            if locked.config_version == version:
                WarehouseAuthorization.objects.filter(pk=binding.pk, status="active").update(
                    validation_status="failed", last_verified_at=None, last_error_code="HUALEI_READ_CHECK_FAILED")
                locked.status = "configured"
                locked.network_enabled = locked.sync_read_enabled = False
                locked.last_verified_at = None
                locked.save(update_fields=["status", "network_enabled", "sync_read_enabled", "last_verified_at", "updated_at"])
                SyncJob.objects.filter(warehouse_authorization=binding).update(is_enabled=False, status="disabled", next_run_at=None)
        raise ValidationError("华磊只读校验失败，未同步库存，请核对配置及网络开关。") from None
    with transaction.atomic():
        Tenant.objects.select_for_update().get(pk=request.user.tenant_id)
        locked = PlatformIntegrationConfig.objects.select_for_update().get(pk=config.pk)
        current = WarehouseAuthorization.objects.select_for_update().get(pk=binding.pk)
        if locked.config_version != version or current.status != "active" or current.external_warehouse_code != binding.external_warehouse_code:
            raise StateConflict("校验期间配置或仓库授权发生变化，请重新校验。")
        current.validation_status = "verified"
        current.last_verified_at = timezone.now()
        current.last_error_code = ""
        current.save(update_fields=["validation_status", "last_verified_at", "last_error_code", "updated_at"])
        locked.status = "verified"
        locked.last_verified_at = current.last_verified_at
        locked.save(update_fields=["status", "last_verified_at", "updated_at"])
        IntegrationAuditLog.objects.create(tenant_id=current.tenant_id, integration_config=locked, actor=request.user,
            action="hualei_warehouse_check", result="success", masked_detail={"warehouse_id": pk,
            "warehouse_code": current.external_warehouse_code, "config_version": version, "inventory_count": len(inventory)})
    current.integration_config = locked
    return success_response({**access_payload(current), "inventory_count": len(inventory)})
