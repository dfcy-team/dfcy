"""Approved, manual ESTP production order submission."""
import hashlib
import json
from urllib import request as http

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.common.exceptions import StateConflict, get_scoped_object_or_404
from apps.common.responses import success_response
from apps.configcenter.models import SystemConfigDefinition, TenantConfigVersion
from apps.configcenter.permissions import IsConfigManager
from apps.configcenter.services import create_config_version
from apps.permissions.api_permissions import IsWarehouseAuthorizationAuthorizer
from apps.tenants.models import Tenant
from .custody import get_custody_backend
from .estp_settings import settings_queryset
from .estp_virtual import EstpVirtualOrder, estp_warehouses
from .models import IntegrationAuditLog
from .warehouse_api_service import execution_gate
from .warehouse_api_contract import operation_for


BASE_URL = "https://openapi2.szestp.com/api/OpenApi/"
ATTEMPT = "estp_production_order_attempt"


class EstpApprovalInput(serializers.Serializer):
    stock_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    country_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    reason = serializers.CharField(min_length=5, max_length=240)


def approval_key(warehouse):
    return f"integrations.estp.order.warehouse_{warehouse.pk}"


def config_lifecycle_usable(config):
    """Shared fail-closed lifecycle gate used by status and order submission."""
    if not config or config.deleted_at is not None or not config.credential_id:
        return False
    if config.status not in {
        config.Status.CONFIGURED, config.Status.VERIFIED, config.Status.ACTIVE,
    }:
        return False
    if config.credential_status not in {
        config.CredentialStatus.CONFIGURED, config.CredentialStatus.EXPIRING,
    }:
        return False
    if config.credential_revoked_at is not None:
        return False
    return config.credential_expires_at is None or config.credential_expires_at > timezone.now()


def production_config_usable(config):
    return bool(
        config_lifecycle_usable(config)
        and config.platform_config.get("base_url", "").lower() == BASE_URL.lower()
    )


def require_production_config(warehouse):
    config = settings_queryset(warehouse).select_for_update().first()
    if not production_config_usable(config):
        raise ValidationError("请先保存 ESTP 正式地址和托管 Token。")
    return config


@api_view(["POST"])
@permission_classes([IsConfigManager])
@transaction.atomic
def submit_production_approval(request, pk):
    warehouse = get_scoped_object_or_404(
        estp_warehouses(request.user, "integrations.warehouse.authorize"), pk=pk,
    )
    serializer = EstpApprovalInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    config = require_production_config(warehouse)
    from .estp_settings import _shared_config_scope_allowed
    if not _shared_config_scope_allowed(request.user, "integrations.config.update", config):
        raise PermissionDenied("没有管理共享 ESTP 配置的权限。")
    definition, _ = SystemConfigDefinition.objects.get_or_create(
        config_key=approval_key(warehouse),
        defaults={"scope_type": "tenant", "value_type": "json", "requires_approval": True,
                  "description": "ESTP 正式仓储订单人工下单准入"},
    )
    if (definition.scope_type, definition.value_type, definition.requires_approval) != ("tenant", "json", True):
        raise StateConflict("ESTP 审批定义不匹配。")
    version = create_config_version(
        definition=definition, actor=request.user, effective_at=timezone.now(),
        value={"integration_id": config.pk, "config_version": config.config_version,
               "stock_id": data["stock_id"], "country_id": data["country_id"], "base_url": BASE_URL},
        change_reason=data["reason"],
    )
    return success_response({"version_id": version.pk, "status": version.status}, status=201)


def approved_mapping(warehouse, config):
    if not production_config_usable(config):
        raise PermissionDenied("ESTP 正式配置或凭据不可用。")
    version = TenantConfigVersion.objects.filter(
        tenant_id=warehouse.tenant_id, config_key=approval_key(warehouse),
        status=TenantConfigVersion.Status.EFFECTIVE, effective_at__lte=timezone.now(),
        definition__requires_approval=True,
    ).first()
    if not version or not version.approved_by_id or version.created_by_id == version.approved_by_id:
        raise PermissionDenied("ESTP 正式下单需要已生效的配置审批。")
    value = version.value
    if (not isinstance(value, dict) or value.get("integration_id") != config.pk
            or value.get("config_version") != config.config_version or value.get("base_url") != BASE_URL
            or not all(type(value.get(k)) is int and value[k] > 0 for k in ("stock_id", "country_id"))):
        raise PermissionDenied("ESTP 地址、凭据或仓库映射已变更，请重新提交审批。")
    return value


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@sensitive_variables("secret", "payload")
def send_order(secret, payload):
    req = http.Request(BASE_URL + "CreateOrder", data=json.dumps(payload).encode(),
                       headers={"SecretKey": secret, "Content-Type": "application/json"}, method="POST")
    with http.build_opener(NoRedirect).open(req, timeout=12) as result:
        response = json.loads(result.read(65536))
    return isinstance(response, dict) and response.get("code", response.get("Code")) == 200


@sensitive_variables("secret", "payload")
def submit_order(actor, data):
    payload = dict(data)
    warehouse_id = payload.pop("warehouse_id")
    reference = hashlib.sha256(payload["CsrefNo"].encode()).hexdigest()
    with transaction.atomic(durable=True):
        Tenant.objects.select_for_update().get(pk=actor.tenant_id)
        warehouse = get_scoped_object_or_404(
            estp_warehouses(actor, "integrations.warehouse.authorize").select_for_update(), pk=warehouse_id,
        )
        config = require_production_config(warehouse)
        mapping = approved_mapping(warehouse, config)
        if any(payload[field] != mapping[key] for field, key in (("StockId", "stock_id"), ("CountryId", "country_id"))):
            raise ValidationError("订单仓库或国家与审批映射不一致。")
        audit = IntegrationAuditLog.objects.filter(
            tenant_id=actor.tenant_id, action=ATTEMPT, masked_detail__order_digest=reference,
        )
        if audit.exists():
            raise StateConflict("该订单参考号已有提交记录，请先核实 ESTP 订单状态。")
        secret = get_custody_backend().retrieve_secret(config.credential_id)
        attempt = IntegrationAuditLog.objects.create(
            tenant_id=actor.tenant_id, integration_config=config, actor=actor, action=ATTEMPT,
            result="blocked", masked_detail={"order_digest": reference, "warehouse_id": warehouse.pk},
        )
    try:
        accepted = send_order(secret, payload)
    except Exception:
        accepted = None
    IntegrationAuditLog.objects.create(
        tenant_id=actor.tenant_id, integration_config=config, actor=actor,
        action="estp_production_order_result", result="success" if accepted else "failed",
        masked_detail={"attempt_id": attempt.pk, "outcome": "accepted" if accepted else "rejected_or_unknown"},
    )
    if not accepted:
        raise APIException("ESTP 未确认接单，请先核实订单状态。系统不会自动重试。")
    return {"status": "accepted", "attempt_id": attempt.pk}


@transaction.non_atomic_requests
@api_view(["POST"])
@permission_classes([IsWarehouseAuthorizationAuthorizer])
def create_production_order(request):
    if getattr(settings, "ESTP_PRODUCTION_ORDER_ENABLED", False) is not True:
        raise PermissionDenied("ESTP formal order submission is disabled.")
    from .production_settings_extensions import effective_estp_contract
    if not effective_estp_contract():
        raise PermissionDenied("ESTP formal contract requires unified production approval.")
    execution_gate(operation_for("order_create"))
    if request.data.get("confirmed") is not True:
        raise ValidationError("请明确确认发送正式订单。")
    if request.data.get("empty_package"):
        raise ValidationError("正式下单入口不接受空包模拟数据。")
    serializer = EstpVirtualOrder(data=request.data)
    serializer.is_valid(raise_exception=True)
    return success_response(submit_order(request.user, serializer.validated_data))
