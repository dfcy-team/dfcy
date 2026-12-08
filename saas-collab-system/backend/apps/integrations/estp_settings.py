"""ESTP connection configuration for the MY004 virtual order workflow."""
from urllib.parse import urlsplit

from django.db import connection, transaction
from apps.tenants.models import Tenant
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError

from apps.common.exceptions import get_scoped_object_or_404
from apps.common.responses import success_response
from apps.permissions.api_permissions import IsIntegrationConfigCollectionUser
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.permissions.ui_p6_scopes import integration_values_allowed
from .credential_service import rotate_config_secrets
from .estp_virtual import ESTP_TEST_CREATE_ORDER, estp_warehouses
from .models import IntegrationAuditLog, PlatformIntegrationConfig


class EstpSettingsInput(serializers.Serializer):
    base_url = serializers.URLField(max_length=500)
    token = serializers.CharField(required=False, max_length=4096, write_only=True)
    version = serializers.IntegerField(min_value=0)
    idempotency_key = serializers.UUIDField()

    def validate_base_url(self, value):
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.query or parts.fragment or not parts.path.rstrip("/").endswith("/api/OpenApi")):
            raise serializers.ValidationError("请填写 HTTPS 的 ESTP /api/OpenApi/ 基础地址。")
        return value.rstrip("/") + "/"


class IsEstpSettingsUser(IsIntegrationConfigCollectionUser):
    def has_permission(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return self.has_action_permission(request, "integrations.config.view")
        return (self.has_action_permission(request, "integrations.config.create")
                or self.has_action_permission(request, "integrations.config.update"))


def settings_queryset(warehouse):
    return PlatformIntegrationConfig.objects.filter(
        tenant_id=warehouse.tenant_id, platform="estp_wms", environment="production",
        account_alias="ESTP-PRODUCTION", deleted_at__isnull=True,
    )


def settings_payload(config):
    return {
        "provider": "estp_wms",
        "base_url": (config.platform_config or {}).get("base_url", ESTP_TEST_CREATE_ORDER.rsplit("/", 1)[0] + "/") if config else ESTP_TEST_CREATE_ORDER.rsplit("/", 1)[0] + "/",
        "version": config.config_version if config else 0,
        "token_configured": bool(config and config.credential_id),
        "mode": "virtual",
        "external_requests_enabled": False,
        "task_sync_enabled": False,
    }


def _shared_config_scope_allowed(actor, permission_code, config):
    """A tenant-shared ESTP token cannot be managed through one warehouse grant."""
    return bool(
        check_user_permission(actor, permission_code)
        and bool(get_permission_data_scopes(actor, permission_code))
        and integration_values_allowed(
            actor, permission_code, platform="estp_wms", environment="production",
            regions=["MY"], config_id=config.pk if config else None, warehouse_id=None,
        )
    )


@sensitive_variables("data")
def save_estp_settings(actor, warehouse, data):
    # Native custody rotation owns its durable request/reconciliation boundary.
    if connection.in_atomic_block:
        raise ValidationError("ESTP 凭据维护不能在外层事务中执行。")
    with transaction.atomic():
        Tenant.objects.select_for_update().get(pk=actor.tenant_id)
        warehouse = get_scoped_object_or_404(estp_warehouses(actor).select_for_update(), pk=warehouse.pk)
        config = settings_queryset(warehouse).select_for_update().first()
        action = "integrations.config.update" if config else "integrations.config.create"
        if not _shared_config_scope_allowed(actor, action, config):
            from apps.common.exceptions import DataScopeDenied
            raise DataScopeDenied("共享 ESTP 配置超出当前权限范围。")
        if data.get("token") and not _shared_config_scope_allowed(actor, "integrations.credential.rotate", config):
            from apps.common.exceptions import DataScopeDenied
            raise DataScopeDenied("没有修改共享 ESTP 凭据的权限。")
        if config is None and data["version"] != 0:
            raise ValidationError({"version": "接入配置已更新，请刷新后重试。"})
        if not data.get("token") and (not config or not config.credential_id):
            raise ValidationError({"token": "首次配置必须填写 Token。"})
        if config is None:
            config = PlatformIntegrationConfig.objects.create(
                tenant_id=warehouse.tenant_id, platform="estp_wms", environment="production",
                account_alias="ESTP-PRODUCTION", created_by=actor, regions=["MY"],
                status=PlatformIntegrationConfig.Status.DRAFT, config_version=0,
            )
        if not data.get("token"):
            if data["version"] != config.config_version:
                raise ValidationError({"version": "接入配置已更新，请刷新后重试。"})
            config.platform_config = {"base_url": data["base_url"], "mode": "virtual"}
            config.network_enabled = config.sync_read_enabled = config.sync_write_enabled = False
            config.config_version += 1
            config.save(update_fields=[
                "platform_config", "network_enabled", "sync_read_enabled",
                "sync_write_enabled", "config_version", "updated_at",
            ])
            IntegrationAuditLog.objects.create(
                tenant_id=config.tenant_id, integration_config=config, actor=actor,
                action="update_estp_settings", result=IntegrationAuditLog.Result.SUCCESS,
                masked_detail={"config_version": config.config_version,
                               "external_requests_enabled": False},
            )
    if data.get("token"):
        # The native service checks idempotency before version CAS; no public
        # settings are changed before it, and no database write follows it.
        get_scoped_object_or_404(estp_warehouses(actor), pk=warehouse.pk)
        if not _shared_config_scope_allowed(actor, "integrations.credential.rotate", config):
            from apps.common.exceptions import DataScopeDenied
            raise DataScopeDenied("没有修改共享 ESTP 凭据的权限。")
        config, _ = rotate_config_secrets(
            config, credentials={"secret": data["token"]}, version=data["version"],
            platform_config={"base_url": data["base_url"], "mode": "virtual"},
            reason="维护 ESTP 仓库接入", actor=actor, idempotency_key=str(data["idempotency_key"]),
        )
    return config


@transaction.non_atomic_requests
@sensitive_post_parameters("token")
@api_view(["GET", "POST"])
@permission_classes([IsEstpSettingsUser])
def estp_settings(request, pk):
    warehouse = get_scoped_object_or_404(estp_warehouses(request.user), pk=pk)
    if request.method == "POST":
        serializer = EstpSettingsInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        config = save_estp_settings(request.user, warehouse, serializer.validated_data)
    else:
        config = settings_queryset(warehouse).first()
        if not _shared_config_scope_allowed(request.user, "integrations.config.view", config):
            from apps.common.exceptions import DataScopeDenied
            raise DataScopeDenied("共享 ESTP 配置超出当前查看范围。")
    return success_response(settings_payload(config))
