import pytest

from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from apps.integrations.models import (
    AdsOAuthSession, MarketplaceStoreAuthorization, SyncJob, authorization_service_write,
    marketplace_identity_key, marketplace_active_identity_key, marketplace_store_binding_key,
)
from tests.test_lazada_store_authorization import lazada_context
from tests.test_cloud583_gmv_keys import gmv_job

pytestmark = pytest.mark.django_db


@pytest.fixture
def gmv_policy_api(gmv_job, monkeypatch):
    job = gmv_job
    actor = job.integration_config.created_by
    config = job.integration_config
    store = job.ads_mapping.store
    store.platform.platform_type = "tiktok"
    store.platform.save(update_fields=["platform_type"])
    config.platform = "tiktok"
    config.regions = [store.country_code]
    config.platform_config = {**(config.platform_config or {}), "api_type": "advertising"}
    config.credential_id = "cre_" + "a" * 32
    config.credential_status = "configured"
    config.contract_version = "synthetic-contract"
    config.network_enabled = config.sync_read_enabled = True
    config.sync_write_enabled = False
    with authorization_service_write():
        config.save(update_fields=["platform", "regions", "platform_config", "credential_id",
                                   "credential_status", "contract_version", "network_enabled",
                                   "sync_read_enabled", "sync_write_enabled"])
    from apps.integrations import ads_sync
    monkeypatch.setattr(ads_sync, "is_module_enabled", lambda *args: True)
    monkeypatch.setattr(ads_sync, "require_live_mode", lambda *args: None)
    monkeypatch.setattr(ads_sync, "get_runtime_setting", lambda *args, **kwargs: True)
    monkeypatch.setattr(ads_sync, "get_runtime_platform_config", lambda *args: {"contract_approved": True})
    monkeypatch.setattr(ads_sync, "configuration_digest", lambda candidate: f"synthetic-{candidate.pk}-{candidate.config_version}")
    mapping = job.ads_mapping
    AdsOAuthSession.objects.create(
        tenant=job.tenant, actor=actor, store=store, integration_config=config, status="bound",
        state_hash="c" * 64, config_fingerprint=ads_sync.configuration_digest(config),
        expires_at=timezone.now() + timedelta(minutes=5), credential_id="cre_" + "b" * 32,
        token_id=mapping.token_id,
        candidates=[{"advertiser_id": mapping.advertiser_id, "currency": mapping.currency,
                     "timezone": mapping.timezone, "verify_state": "verified",
                     "verified_at": timezone.now().isoformat()}],
        binding_results=[{"mapping_id": mapping.pk, "advertiser_id": mapping.advertiser_id}],
    )
    identity = marketplace_identity_key("tiktok", store.country_code, "shop-123")
    with authorization_service_write():
        MarketplaceStoreAuthorization.objects.create(
            tenant=job.tenant, store=store, integration_config=config, platform="tiktok",
            region=store.country_code, platform_store_id="shop-123", platform_identity_key=identity,
            active_platform_identity_key=marketplace_active_identity_key(
                "tiktok", store.country_code, "shop-123", "advertising"),
            active_store_binding_key=marketplace_store_binding_key(
                job.tenant_id, "tiktok", store.pk, "advertising"),
            merchant_subject_id="synthetic-merchant", credential_id="synthetic-reference",
            token_id="synthetic-token-reference", shop_cipher="synthetic-shop-cipher", status="active",
            expires_at=timezone.now() + timedelta(days=1), created_by=actor, updated_by=actor,
        )
    job.sync_scope = {**(job.sync_scope or {}), "execution_mode": "live_readonly",
                      "gmv_max": {"actor_id": actor.pk}}
    job.save(update_fields=["sync_scope"])
    client = APIClient()
    client.force_authenticate(actor)
    return client, job, actor


def test_gmv_policy_api_preview_and_update_use_independent_authorized_plan(gmv_policy_api):
    client, job, _actor = gmv_policy_api
    preview_url = f"/api/internal/integrations/sync-jobs/{job.pk}/schedule-preview/"
    update_url = f"/api/internal/integrations/sync-jobs/{job.pk}/"
    first = client.post(preview_url, {"execution_mode": "live_readonly"}, format="json")
    second = client.post(preview_url, {"execution_mode": "live_readonly"}, format="json")
    assert first.status_code == second.status_code == 200, (first.data, second.data)
    plan = first.data["data"]["gmv_max_plan"]
    assert plan["mapping_id"] == job.ads_mapping_id and plan["days"]
    assert second.data["data"]["gmv_max_plan"] == plan
    assert first.data["data"]["collection_range"] is None
    updated = client.patch(update_url, {"execution_budget_seconds": 300}, format="json")
    assert updated.status_code == 200
    job.refresh_from_db()
    assert "gmv_max_plan" not in job.sync_scope
    assert job.sync_scope["gmv_max"]["actor_id"] == _actor.pk


@pytest.mark.parametrize("values", [
    {"execution_mode": "simulation"},
    {"query_mode": "range", "range_start_at": "2026-11-01", "range_end_at": "2026-11-02"},
    {"max_pages": 2},
])
def test_gmv_policy_api_rejects_basic_only_controls(gmv_policy_api, values):
    client, job, _actor = gmv_policy_api
    response = client.post(
        f"/api/internal/integrations/sync-jobs/{job.pk}/schedule-preview/", values, format="json",
    )
    assert response.status_code == 400


def test_gmv_policy_api_rejects_out_of_scope_actor(gmv_policy_api):
    client, job, _actor = gmv_policy_api
    job.sync_scope["gmv_max"]["actor_id"] = 2147483647
    job.save(update_fields=["sync_scope"])
    response = client.post(
        f"/api/internal/integrations/sync-jobs/{job.pk}/schedule-preview/",
        {"execution_mode": "live_readonly"}, format="json",
    )
    assert response.status_code == 400
