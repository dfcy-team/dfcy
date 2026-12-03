import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.configcenter.models import ConfigChangeLog, SystemConfigDefinition, TenantConfigVersion
from apps.integrations.hualei_production_settings import CONFIG_KEY, get_contract_override
from apps.integrations.hualei_wms import contract_approved
from apps.integrations.production_settings import validate_runtime_config
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.tenants.models import Tenant

URL = '/api/internal/integrations/production-settings/hualei/'
pytestmark = pytest.mark.django_db


@pytest.fixture
def actors():
    tenant = Tenant.objects.create(code='hu-config-tests', name='Hu config tests')
    result = []
    for name in ('creator', 'approver', 'viewer', 'outsider'):
        user = CustomUser.objects.create_user(username='hu-' + name, tenant=tenant, user_type='internal')
        role = Role.objects.create(tenant=tenant, name=name, code='hu-' + name)
        codes = ['config.view', 'config.system.manage'] if name != 'outsider' else ['config.view']
        if name in ('creator', 'approver'):
            codes += ['config.manage', 'config.approve', 'config.rollback']
        for code in codes:
            permission, _ = Permission.objects.get_or_create(code=code, defaults={'name':code,'module':'config','action':code.rsplit('.',1)[-1]})
            role.permissions.add(permission)
        UserRole.objects.create(tenant=tenant, user=user, role=role)
        DataScope.objects.create(tenant=tenant, role=role, scope_type=DataScope.ScopeType.ALL)
        client = APIClient(); client.force_authenticate(user=user)
        result.append((user, client))
    return result


def create(client, value, latest=0, effective=0):
    return client.post(URL, {'contract_approved': value, 'expected_latest_version': latest,
        'expected_effective_version': effective, 'change_reason': '测试华磊合同只读配置'}, format='json')


def action(client, version_id, name, latest, effective):
    return client.post(URL + f'versions/{version_id}/{name}/', {
        'expected_latest_version': latest, 'expected_effective_version': effective,
        'change_reason': '测试华磊合同审批操作'}, format='json')


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_get_preserves_deployment_and_does_not_create_records(actors):
    response = actors[2][1].get(URL)
    assert response.status_code == 200
    assert response.data['data']['contract_approved'] is True
    assert response.data['data']['latest_version'] == 0
    assert not response.data['data']['permissions']['can_create']
    assert not SystemConfigDefinition.objects.filter(config_key=CONFIG_KEY).exists()
    assert not TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).exists()


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_independent_revocation_requires_another_admin_and_overrides_native_flag(actors):
    creator, approver = actors[0][1], actors[1][1]
    response = create(creator, False)
    assert response.status_code == 201
    version = response.data['data']['pending_version']
    assert response.data['data']['contract_approved'] is True
    assert action(creator, version['id'], 'approve', 1, 0).status_code == 400
    response = action(approver, version['id'], 'approve', 1, 0)
    assert response.status_code == 200
    assert response.data['data']['contract_approved'] is False
    assert get_contract_override() is False and contract_approved() is False
    assert not TenantConfigVersion.objects.filter(config_key='integrations.production.runtime').exists()
    assert ConfigChangeLog.objects.filter(config_key=CONFIG_KEY).count() == 2


def test_permissions_anonymous_and_all_scope(actors):
    assert APIClient().get(URL).status_code == 401
    assert actors[3][1].get(URL).status_code == 403
    assert create(actors[2][1], True).status_code == 403
    # A non-ALL assignment must not inherit access from a bare permission code.
    DataScope.objects.filter(role__code='hu-creator').update(scope_type=DataScope.ScopeType.OWN)
    assert create(actors[0][1], True).status_code == 403


def test_stale_creation_and_cross_key_approval_are_rejected(actors):
    creator, approver = actors[0][1], actors[1][1]
    assert create(creator, True).status_code == 201
    assert create(creator, False).status_code == 409
    assert create(creator, False, latest=1).status_code == 201
    old = TenantConfigVersion.objects.get(config_key=CONFIG_KEY, version=1)
    assert action(approver, old.pk, 'approve', 2, 0).status_code == 400
    assert action(approver, 999999, 'approve', 2, 0).status_code == 404
    assert TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).count() == 2


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_rollback_creates_new_pending_version_without_enabling_policy(actors):
    creator, approver = actors[0][1], actors[1][1]
    v1 = create(creator, True).data['data']['pending_version']
    assert action(approver, v1['id'], 'approve', 1, 0).status_code == 200
    v2 = create(creator, False, latest=1, effective=1).data['data']['pending_version']
    assert action(approver, v2['id'], 'approve', 2, 1).status_code == 200
    response = action(creator, v1['id'], 'rollback', 2, 2)
    assert response.status_code == 201
    assert response.data['data']['contract_approved'] is False
    assert response.data['data']['pending_version']['version'] == 3
    assert response.data['data']['pending_version']['value'] is True
    assert TenantConfigVersion.objects.get(pk=v1['id']).status == 'superseded'


@pytest.mark.parametrize('value', [1, 'true', None, {'secret': 'do-not-store'}])
def test_only_boolean_values_are_accepted(actors, value):
    assert create(actors[0][1], value).status_code == 400
    assert not TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).exists()


def test_shared_runtime_never_normalizes_hualei_into_old_worker_documents():
    assert 'hualei_wms' not in validate_runtime_config({}).get('platforms', {})
    from django.core.exceptions import ValidationError
    with pytest.raises(ValidationError):
        validate_runtime_config({'platforms': {'hualei_wms': {'contract_approved': True}}})


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_database_failure_never_falls_back_to_enabled_deployment(monkeypatch):
    from django.db import OperationalError
    from apps.integrations import hualei_production_settings
    monkeypatch.setattr(hualei_production_settings.SystemConfigDefinition.objects, 'filter',
                        lambda **kwargs: (_ for _ in ()).throw(OperationalError('synthetic failure')))
    assert get_contract_override() is False and contract_approved() is False


@override_settings(HUALEI_WMS_CONTRACT_APPROVED=True)
def test_invalid_definition_fails_closed_without_exposing_untyped_values():
    SystemConfigDefinition.objects.create(config_key=CONFIG_KEY, scope_type='system', value_type='json',
                                         requires_approval=False, default_value={})
    assert get_contract_override() is False and contract_approved() is False


def test_generic_config_endpoints_cannot_bypass_dedicated_policy_checks(actors):
    from django.utils import timezone
    creator, approver = actors[0][1], actors[1][1]
    pending = create(creator, True).data['data']['pending_version']
    response = creator.post('/api/internal/config/values/', {
        'config_key': CONFIG_KEY, 'value': False, 'effective_at': timezone.now().isoformat()}, format='json')
    assert response.status_code == 422
    assert approver.post(f"/api/internal/config/values/{pending['id']}/approve/", {}, format='json').status_code == 422
    assert creator.post(f"/api/internal/config/values/{pending['id']}/rollback/", {}, format='json').status_code == 422
    assert TenantConfigVersion.objects.filter(config_key=CONFIG_KEY).count() == 1
    assert TenantConfigVersion.objects.get(pk=pending['id']).status == 'pending_approval'
    assert creator.get('/api/internal/config/values/', {'config_key': CONFIG_KEY}).status_code == 200
    normal = SystemConfigDefinition.objects.create(config_key='tests.normal.boolean', scope_type='system',
        value_type='boolean', requires_approval=True, default_value=False)
    assert creator.post('/api/internal/config/values/', {'config_key': normal.config_key, 'value': True,
        'effective_at': timezone.now().isoformat()}, format='json').status_code == 201


def test_resource_readiness_resolves_same_independent_contract_as_client(actors):
    from apps.integrations.readiness_service import _resource_readiness
    creator, approver = actors[0][1], actors[1][1]
    pending = create(creator, True).data['data']['pending_version']
    assert action(approver, pending['id'], 'approve', 1, 0).status_code == 200
    assert _resource_readiness('hualei_wms')['inventory_snapshot']['contract_approved'] is True
    pending = create(creator, False, latest=1, effective=1).data['data']['pending_version']
    assert action(approver, pending['id'], 'approve', 2, 1).status_code == 200
    assert _resource_readiness('hualei_wms')['inventory_snapshot']['contract_approved'] is False
