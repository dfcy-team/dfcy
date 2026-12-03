"""Separately versioned Hualei approval, compatible with older runtime readers."""
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from apps.common.exceptions import StateConflict, get_scoped_object_or_404
from apps.common.responses import success_response
from apps.configcenter.models import ConfigChangeLog, SystemConfigDefinition, TenantConfigVersion
from apps.configcenter.services import approve_config_version, create_config_version, rollback_config_version
from .production_settings_api import (
    IsProductionSettingsViewer, IsProductionSettingsManager,
    IsProductionSettingsApprover, IsProductionSettingsRollbackManager, _has_all_scope,
)

CONFIG_KEY = "integrations.hualei.contract_approved"


def _valid_definition(definition):
    return (definition.scope_type == "system" and definition.value_type == "boolean"
            and definition.requires_approval is True and definition.is_sensitive is False
            and definition.default_value is False)


def _versions():
    return TenantConfigVersion.objects.filter(config_key=CONFIG_KEY, scope_key="system", tenant__isnull=True)


def _effective_version():
    return (_versions().filter(status=TenantConfigVersion.Status.EFFECTIVE, effective_at__lte=timezone.now())
            .select_related("definition").order_by("-version").first())


def _valid_approved(version):
    return (type(version.value) is bool and _valid_definition(version.definition)
            and version.approved_by_id is not None and version.approved_by_id != version.created_by_id)


def get_contract_override():
    """None means no version has taken over the already approved deployment.

    A stored denial or invalid approval must never fall back to an enabled flag.
    No value is added to integrations.production.runtime.
    """
    try:
        from .production_settings_extensions import hualei_value_for_version
        from .production_settings import runtime_snapshot
        snapshot = runtime_snapshot()
        runtime_version = TenantConfigVersion.objects.filter(
            pk=snapshot.get("version_id"), config_key="integrations.production.runtime",
            scope_key="system",
        ).first()
        if runtime_version is not None:
            return hualei_value_for_version(runtime_version)
        definition = SystemConfigDefinition.objects.filter(config_key=CONFIG_KEY).first()
        if definition is None:
            return None
        if definition is not None and not _valid_definition(definition):
            return False
        version = _effective_version()
        if version is not None:
            return version.value if _valid_approved(version) else False
        if _versions().filter(status=TenantConfigVersion.Status.SUPERSEDED).exists():
            return False
        return None
    except DatabaseError:
        return False


def _require(request, permission):
    if not permission().has_permission(request, None):
        raise PermissionDenied("没有华磊生产环境配置的操作权限或全范围数据权限。")


def _can(actor, code):
    return _has_all_scope(actor, "config.system.manage") and _has_all_scope(actor, code)


def _service(function, **kwargs):
    try:
        return function(**kwargs)
    except DjangoValidationError as exc:
        raise ValidationError(str(exc)) from None


def _snapshot(actor):
    from .hualei_wms import contract_approved
    history = list(_versions().select_related("definition").order_by("-version")[:20])
    latest = history[0].version if history else 0
    effective = _effective_version()
    reasons = {}
    for number, detail in ConfigChangeLog.objects.filter(
        config_key=CONFIG_KEY, scope_key="system", to_version__in=[v.version for v in history],
        action__in=[ConfigChangeLog.Action.CREATE_VERSION, ConfigChangeLog.Action.ROLLBACK],
    ).order_by("-id").values_list("to_version", "masked_detail"):
        if number not in reasons and isinstance(detail, dict):
            reasons[number] = detail.get("change_reason", "")
    def serialize(version):
        if version is None:
            return None
        valid = type(version.value) is bool and _valid_definition(version.definition)
        return {"id": version.pk, "version": version.version, "value": version.value if valid else None,
                "status": version.status, "created_by_id": version.created_by_id,
                "approved_by_id": version.approved_by_id, "effective_at": version.effective_at,
                "change_reason": reasons.get(version.version, ""),
                "can_approve": valid and _can(actor, "config.approve") and version.created_by_id != actor.pk
                    and version.status == "pending_approval" and version.version == latest,
                "can_rollback": valid and _can(actor, "config.rollback")
                    and version.status in {"effective", "superseded"}}
    return {"contract_approved": contract_approved(), "current_version": serialize(effective),
            "pending_version": next((serialize(v) for v in history if v.status == "pending_approval"), None),
            "latest_version": latest, "versions": [serialize(v) for v in history],
            "permissions": {"can_create": _can(actor, "config.manage"),
                            "can_approve": _can(actor, "config.approve"),
                            "can_rollback": _can(actor, "config.rollback")}}


class VersionAction(serializers.Serializer):
    expected_effective_version = serializers.IntegerField(min_value=0)
    expected_latest_version = serializers.IntegerField(min_value=0)
    change_reason = serializers.CharField(min_length=5, max_length=240, trim_whitespace=True)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields):
            raise serializers.ValidationError("请求包含不支持的字段。")
        return super().to_internal_value(data)


class CreateVersion(VersionAction):
    contract_approved = serializers.JSONField()

    def validate_contract_approved(self, value):
        if type(value) is not bool:
            raise serializers.ValidationError("合同审批状态必须是布尔值。")
        return value


def _locked_definition():
    definition, _ = SystemConfigDefinition.objects.get_or_create(config_key=CONFIG_KEY, defaults={
        "scope_type": "system", "value_type": "boolean", "default_value": False,
        "is_sensitive": False, "requires_approval": True, "description": "华磊 WMS 库存只读合同审批",
    })
    definition = SystemConfigDefinition.objects.select_for_update().get(pk=definition.pk)
    if not _valid_definition(definition):
        raise ValidationError("华磊审批定义不符合双人审批要求，配置未更改。")
    return definition


def _assert_expected(payload):
    latest = _versions().order_by("-version").values_list("version", flat=True).first() or 0
    current = _effective_version()
    if (latest != payload["expected_latest_version"]
            or (current.version if current else 0) != payload["expected_effective_version"]):
        raise StateConflict("华磊生产配置已更新，请刷新后重试。")


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def collection(request):
    if request.method != "GET":
        raise StateConflict("华磊合同审批已并入平台生产 API 配置，请使用统一提交与审批流程。")
    _require(request, IsProductionSettingsViewer)
    return success_response(_snapshot(request.user))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def approve(request, pk):
    raise StateConflict("华磊合同审批已并入平台生产 API 配置，请审批对应的统一配置版本。")


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def rollback(request, pk):
    raise StateConflict("华磊合同回滚已并入平台生产 API 配置，请从统一配置版本创建回滚。")
