import pytest
from django.core.exceptions import ValidationError

from apps.integrations.production_settings_extensions import split_hualei_runtime_value
from apps.integrations.production_settings import validate_runtime_config
from apps.accounts.models import CustomUser
from apps.configcenter.models import ConfigChangeLog, SystemConfigDefinition, TenantConfigVersion
from apps.tenants.models import Tenant
from django.utils import timezone
from datetime import timedelta
from rest_framework.test import APIClient
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.configcenter.services import activate_due_config_versions
from apps.integrations.production_settings import SAFE_DEFAULTS, runtime_snapshot
from apps.integrations.hualei_production_settings import get_contract_override


def test_hualei_is_removed_before_legacy_runtime_validation():
    value = {"network": {}, "platforms": {
        "lazada": {}, "shopee": {}, "tiktok": {}, "jifeng_wms": {}, "best_ecapi": {},
        "hualei_wms": {"contract_approved": True},
    }}
    runtime, approved = split_hualei_runtime_value(value)
    assert approved is True
    assert "hualei_wms" not in runtime["platforms"]
    assert "hualei_wms" not in validate_runtime_config(runtime)["platforms"]
    assert "hualei_wms" in value["platforms"]


@pytest.mark.parametrize("value", [1, "true", None, {"contract_approved": 1},
                                    {"contract_approved": True, "unexpected": False}])
def test_hualei_sidecar_requires_only_a_real_boolean(value):
    with pytest.raises(ValidationError):
        split_hualei_runtime_value({"platforms": {"hualei_wms": value}})


def test_omitted_hualei_value_is_preserved_as_unspecified():
    runtime, approved = split_hualei_runtime_value({"platforms": {"lazada": {}}})
    assert approved is None
    assert runtime == {"platforms": {"lazada": {}}}


@pytest.mark.django_db
def test_pending_parent_inherits_last_approved_sidecar_and_malformed_value_fails_closed():
    tenant = Tenant.objects.create(code="runtime-ext-tests", name="Runtime extension tests")
    creator = CustomUser.objects.create_user(username="runtime-ext-creator", tenant=tenant, user_type="internal")
    approver = CustomUser.objects.create_user(username="runtime-ext-approver", tenant=tenant, user_type="internal")
    definition, _ = SystemConfigDefinition.objects.update_or_create(
        config_key="integrations.production.runtime", defaults={
            "scope_type": "system", "value_type": "json",
            "requires_approval": True, "default_value": {},
        },
    )
    old = TenantConfigVersion(
        definition=definition, config_key=definition.config_key, scope_key="system", version=50,
        value={"platforms": {"lazada": {}}}, status="superseded", effective_at=timezone.now(),
        created_by=creator, approved_by=approver,
    )
    old._config_service_write = True
    old.save()
    log = ConfigChangeLog(
        config_key=definition.config_key, scope_key="system", to_version=50, actor=creator,
        action=ConfigChangeLog.Action.CREATE_VERSION, masked_detail={"hualei_contract_approved": False},
    )
    log._config_service_write = True
    log.save()
    pending = TenantConfigVersion(
        definition=definition, config_key=definition.config_key, scope_key="system", version=51,
        value={"platforms": {"lazada": {}}}, status="pending_approval", effective_at=timezone.now(),
        created_by=creator,
    )
    pending._config_service_write = True
    pending.save()
    from apps.integrations.production_settings_extensions import hualei_value_for_version
    assert hualei_value_for_version(pending) is False


@pytest.mark.django_db
def test_unified_parent_version_approval_delayed_activation_and_rollback(monkeypatch):
    tenant = Tenant.objects.create(code="runtime-api-tests", name="Runtime API tests")
    actors = []
    actor_users = []
    for name in ("creator", "approver"):
        user = CustomUser.objects.create_user(username="runtime-api-" + name, tenant=tenant, user_type="internal")
        role = Role.objects.create(tenant=tenant, name=name, code="runtime-api-" + name)
        for code in ("config.system.manage", "config.view", "config.manage", "config.approve", "config.rollback"):
            permission, _ = Permission.objects.get_or_create(code=code, defaults={"name": code, "module": "config", "action": code.rsplit(".", 1)[-1]})
            role.permissions.add(permission)
        UserRole.objects.create(tenant=tenant, user=user, role=role)
        DataScope.objects.create(tenant=tenant, role=role, scope_type=DataScope.ScopeType.ALL)
        actor_users.append(user)
        client = APIClient(); client.force_authenticate(user=user); actors.append(client)
    creator_user, approver_user = actor_users
    creator, approver = actors
    definition, _ = SystemConfigDefinition.objects.update_or_create(
        config_key="integrations.production.runtime", defaults={
            "scope_type": "system", "value_type": "json",
            "requires_approval": True, "default_value": {},
        },
    )
    base = {**SAFE_DEFAULTS, "platforms": {k: dict(v) for k, v in SAFE_DEFAULTS["platforms"].items()}}
    base.pop("modules", None)
    url = "/api/internal/integrations/production-settings/"
    def submit(value, reason="统一测试变更"):
        return creator.post(url, {"value": value, "change_reason": reason}, format="json")
    def approve(version, reason="统一测试审批"):
        return approver.post(f"{url}versions/{version}/", {"change_reason": reason}, format="json")
    v1_value = {**base, "platforms": {**base["platforms"], "hualei_wms": {"contract_approved": True}}}
    first = submit(v1_value)
    assert first.status_code == 201, first.data
    first_version = first.data["data"]["version"]
    persisted = TenantConfigVersion.objects.get(pk=first_version["id"])
    assert set(persisted.value["platforms"]) == set(base["platforms"])
    first_log = ConfigChangeLog.objects.get(config_key=definition.config_key, to_version=1, action="create_version")
    assert first_log.masked_detail["hualei_contract_approved"] is True
    assert approve(first_version["id"]).status_code == 200
    assert get_contract_override() is True
    second_value = {**base, "platforms": {**base["platforms"], "hualei_wms": {"contract_approved": False}}}
    second = submit(second_value)
    second_version = second.data["data"]["version"]
    assert second_version["change_summary"].startswith("华磊库存只读合同：撤销；")
    assert get_contract_override() is True
    assert approve(second_version["id"]).status_code == 200
    assert get_contract_override() is False
    future = timezone.now() + timedelta(days=1)
    delayed_value = {**base, "platforms": dict(base["platforms"])}
    delayed = creator.post(url, {"value": delayed_value, "effective_at": future.isoformat(), "change_reason": "延时配置生效"}, format="json")
    assert delayed.status_code == 201
    delayed_version = delayed.data["data"]["version"]
    assert delayed_version["value"]["platforms"]["hualei_wms"]["contract_approved"] is False
    assert approve(delayed_version["id"]).status_code == 200
    assert get_contract_override() is False
    monkeypatch.setattr("django.utils.timezone.now", lambda: future + timedelta(seconds=1))
    activate_due_config_versions(now=future + timedelta(seconds=1), config_key=definition.config_key)
    assert get_contract_override() is False
    rollback = creator.post(f"{url}versions/{first_version['id']}/rollback/", {"change_reason": "恢复批准合同"}, format="json")
    assert rollback.status_code == 201
    rolled = rollback.data["data"]
    assert rolled["value"]["platforms"]["hualei_wms"]["contract_approved"] is True
    assert approve(rolled["id"]).status_code == 200
    assert get_contract_override() is True
