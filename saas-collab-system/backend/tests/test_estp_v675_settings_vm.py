import uuid

import pytest
from django.contrib.auth import get_user_model
from rest_framework.exceptions import ValidationError
from django.db import transaction
from unittest.mock import patch

from apps.integrations.models import (
    CredentialMutationRequest, IntegrationAuditLog, PlatformIntegrationConfig,
)
from apps.integrations.estp_settings import save_estp_settings, settings_payload
from apps.integrations.estp_virtual import estp_warehouses
from apps.integrations.credential_service import rotate_config_secrets
from apps.integrations.models import authorization_service_write
from apps.masterdata.models import PlatformMaster, WarehouseMaster
from apps.tenants.models import Tenant


pytestmark = pytest.mark.django_db(transaction=True)


class FakeCustody:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def store_secrets(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("synthetic custody failure")
        return {
            "credential_id": "custody-credential-12345",
            "token_id": "custody-token-123456",
            "reference_version": kwargs["reference_version"],
            "credential_mask": {"configured": "********"},
        }

    def revoke(self, *args, **kwargs):
        return {"status": "revoked"}


@pytest.fixture
def estp_context():
    tenant = Tenant.objects.create(name="ESTP test", code=f"estp-{uuid.uuid4().hex[:10]}")
    actor = get_user_model().objects.create_user(
        username=f"estp-{uuid.uuid4().hex[:10]}", tenant=tenant,
        user_type="internal", is_superuser=True,
    )
    platform = PlatformMaster.objects.create(
        tenant=tenant, code=f"estp-{uuid.uuid4().hex[:8]}", name="ESTP",
        platform_type="warehouse_third_party", warehouse_connector_state="selected",
        warehouse_connector_key="estp_wms",
    )
    warehouse = WarehouseMaster.objects.create(
        tenant=tenant, code=f"my-{uuid.uuid4().hex[:8]}", name="MY ESTP",
        country_code="MY", warehouse_type="third_party", service_platform=platform,
    )
    config = PlatformIntegrationConfig.objects.create(
        tenant=tenant, platform="estp_wms", environment="production",
        account_alias="ESTP-PRODUCTION", created_by=actor, regions=["MY"],
        status=PlatformIntegrationConfig.Status.DRAFT,
    )
    return tenant, actor, warehouse, config


def request_data(version=1, url="https://openapi2.szestp.com/api/OpenApi/", key=None):
    return {"base_url": url, "token": "synthetic-only", "version": version,
            "idempotency_key": str(key or uuid.uuid4())}


def patch_access():
    return patch("apps.integrations.estp_settings._shared_config_scope_allowed", return_value=True)


def test_rotation_atomically_stores_metadata_references_and_closed_flags(estp_context):
    tenant, actor, warehouse, config = estp_context
    custody = FakeCustody()
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        saved = save_estp_settings(actor, warehouse, request_data())

    saved.refresh_from_db()
    assert saved.platform_config == {"base_url": "https://openapi2.szestp.com/api/OpenApi/", "mode": "virtual"}
    assert saved.credential_id == "custody-credential-12345"
    assert saved.credential_status == PlatformIntegrationConfig.CredentialStatus.CONFIGURED
    assert saved.config_version == 2
    assert saved.network_enabled is saved.sync_read_enabled is saved.sync_write_enabled is False
    operation = CredentialMutationRequest.objects.get(integration_config=saved)
    assert operation.status == CredentialMutationRequest.Status.COMPLETED
    assert operation.response_metadata["config_version"] == 2
    assert IntegrationAuditLog.objects.filter(integration_config=saved, action="rotate_credential", result="success").exists()


def test_same_request_replay_is_idempotent_and_different_payload_key_reuse_has_no_custody_side_effect(estp_context):
    _, actor, warehouse, _ = estp_context
    custody = FakeCustody()
    key = str(uuid.uuid4())
    first = request_data(key=key)
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        saved = save_estp_settings(actor, warehouse, first)
        replay = save_estp_settings(actor, warehouse, dict(first))
        assert replay.pk == saved.pk
        assert len(custody.calls) == 1
        changed = request_data(url="https://example.test/api/OpenApi/", key=key)
        with pytest.raises(Exception):
            save_estp_settings(actor, warehouse, changed)
    saved.refresh_from_db()
    assert len(custody.calls) == 1
    assert saved.platform_config["base_url"] == first["base_url"]
    assert CredentialMutationRequest.objects.count() == 1


def test_stale_version_and_outer_atomic_are_rejected_before_custody(estp_context):
    _, actor, warehouse, _ = estp_context
    custody = FakeCustody()
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        with pytest.raises(Exception):
            save_estp_settings(actor, warehouse, request_data(version=9))
        assert custody.calls == []
        with transaction.atomic(), pytest.raises(ValidationError):
            save_estp_settings(actor, warehouse, request_data())
        assert custody.calls == []


def test_custody_failure_keeps_failed_mutation_and_does_not_publish_settings(estp_context):
    _, actor, warehouse, config = estp_context
    custody = FakeCustody(fail=True)
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        with pytest.raises(Exception):
            save_estp_settings(actor, warehouse, request_data())
    config.refresh_from_db()
    assert config.platform_config == {}
    assert config.config_version == 1
    operation = CredentialMutationRequest.objects.get(integration_config=config)
    assert operation.status == CredentialMutationRequest.Status.FAILED
    assert not IntegrationAuditLog.objects.filter(integration_config=config, action="stage_estp_settings").exists()


def test_scope_denial_prevents_config_creation(estp_context):
    tenant, actor, warehouse, _ = estp_context
    PlatformIntegrationConfig.objects.filter(tenant=tenant).delete()
    with patch("apps.integrations.estp_settings._shared_config_scope_allowed", return_value=False):
        with pytest.raises(Exception):
            save_estp_settings(actor, warehouse, request_data())
    assert PlatformIntegrationConfig.objects.filter(tenant=tenant, platform="estp_wms").count() == 0


def test_first_token_post_uses_absent_configuration_version_zero(estp_context):
    tenant, actor, warehouse, _ = estp_context
    PlatformIntegrationConfig.objects.filter(tenant=tenant).delete()
    custody = FakeCustody()
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        saved = save_estp_settings(actor, warehouse, request_data(version=0))
    saved.refresh_from_db()
    assert saved.config_version == 1
    assert saved.platform_config["mode"] == "virtual"
    assert saved.credential_id == "custody-credential-12345"
    assert CredentialMutationRequest.objects.filter(integration_config=saved, status="completed").exists()


def test_selected_connector_change_invalidates_already_constructed_queryset(estp_context):
    _, actor, warehouse, _ = estp_context
    admitted = estp_warehouses(actor)
    assert admitted.filter(pk=warehouse.pk).exists()
    PlatformMaster.objects.filter(pk=warehouse.service_platform_id).update(warehouse_connector_key="hualei_wms")
    assert not admitted.filter(pk=warehouse.pk).exists()


def test_disabled_config_is_rejected_under_native_lock_before_custody(estp_context):
    _, actor, _, config = estp_context
    PlatformIntegrationConfig.objects.filter(pk=config.pk).update(status=PlatformIntegrationConfig.Status.DISABLED)
    custody = FakeCustody()
    with patch("apps.integrations.credential_service.get_custody_backend", return_value=custody):
        with pytest.raises(Exception):
            rotate_config_secrets(config, credentials={"secret": "synthetic-only"},
                version=config.config_version, reason="test", actor=actor,
                idempotency_key=str(uuid.uuid4()), platform_config={"base_url": "https://example.test/"})
    assert not custody.calls
    config.refresh_from_db()
    assert config.status == PlatformIntegrationConfig.Status.DISABLED
    assert config.platform_config == {}


def test_database_failure_after_external_rotation_preserves_reconcile(estp_context):
    _, actor, warehouse, config = estp_context
    with authorization_service_write():
        config.credential_id = "old-synthetic-reference"
        config.token_id = "old-synthetic-token"
        config.credential_status = PlatformIntegrationConfig.CredentialStatus.CONFIGURED
        config.status = PlatformIntegrationConfig.Status.CONFIGURED
        config.save()
    custody = FakeCustody()
    custody.retrieve_secret = lambda reference: {"secret": "synthetic-previous"}
    custody.rotate_secrets = custody.store_secrets
    real_save = PlatformIntegrationConfig.save
    def fail_reference_commit(instance, *args, **kwargs):
        if "credential_id" in (kwargs.get("update_fields") or ()):
            raise RuntimeError("synthetic post-custody database failure")
        return real_save(instance, *args, **kwargs)
    with patch_access(), patch("apps.integrations.credential_service.get_custody_backend", return_value=custody), patch.object(PlatformIntegrationConfig, "save", fail_reference_commit):
        with pytest.raises(Exception):
            save_estp_settings(actor, warehouse, request_data())
    config.refresh_from_db()
    assert len(custody.calls) == 1
    assert config.credential_id == "old-synthetic-reference"
    assert config.platform_config == {}
    assert config.credential_status == PlatformIntegrationConfig.CredentialStatus.RECONCILE_REQUIRED
    assert CredentialMutationRequest.objects.get(integration_config=config).status == "failed"
    assert IntegrationAuditLog.objects.filter(integration_config=config, result="failed", masked_detail__reconcile_required=True).exists()
    assert settings_payload(config)["base_url"].endswith("/api/OpenApi/")
