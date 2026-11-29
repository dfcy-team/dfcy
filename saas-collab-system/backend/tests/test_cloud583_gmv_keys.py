import hashlib
from unittest.mock import patch

import pytest

from apps.integrations.models import SyncCursor, SyncJob, SyncRun, TikTokAdsAdvertiserMapping
from apps.integrations.sync_services import run_sync_job
from tests.test_lazada_store_authorization import lazada_context
from tests.test_sync_runtime_budget import TwoPageAdapter


pytestmark = pytest.mark.django_db


class SyntheticGmvAdapter(TwoPageAdapter):
    def release(self):
        pass


@pytest.fixture
def gmv_job(lazada_context):
    _, store, config = lazada_context
    store.platform.platform_type = "tiktok"
    store.platform.save(update_fields=["platform_type"])
    config.platform = "tiktok"
    config.platform_config = {**(config.platform_config or {}), "api_type": "advertising"}
    config.save(update_fields=["platform", "platform_config"])
    mapping = TikTokAdsAdvertiserMapping.objects.create(
        tenant=config.tenant, store=store, integration_config=config,
        advertiser_id="12345", token_id="tok_" + "d" * 32,
        currency="PHP", timezone="Asia/Manila", enabled=True,
    )
    return SyncJob.objects.create(
        tenant=config.tenant, integration_config=config, ads_mapping=mapping,
        resource_type="gmv_max_report", schedule_type="manual", is_enabled=True,
        status=SyncJob.Status.IDLE,
    )


def _run(job, adapter, key=None, sequence=0):
    with patch("apps.integrations.sync_services.require_sync_read_capability"), \
         patch("apps.integrations.sync_services.record_sync_source_decision"):
        return run_sync_job(job, adapter=adapter, idempotency_key=key,
                            resume_sequence=sequence, retry_wait=lambda _: None)


def test_gmv_without_key_gets_stable_generated_key_and_cursor(gmv_job):
    run, created = _run(gmv_job, SyntheticGmvAdapter())

    assert created
    assert run.idempotency_key
    assert run.status == SyncRun.Status.SUCCESS
    expected_cursor = "gmv:" + hashlib.sha256(run.idempotency_key.encode()).hexdigest()
    assert SyncCursor.objects.get(sync_job=gmv_job).cursor_key == expected_cursor


def test_gmv_initial_claim_does_not_adopt_legacy_basic_ads_scope(gmv_job):
    key = 'gmv-cloud583-legacy-basic-queued'
    queued = SyncRun.objects.create(
        tenant=gmv_job.tenant, sync_job=gmv_job, run_id=key,
        idempotency_key=key, status=SyncRun.Status.QUEUED,
        masked_log={'runtime_budget': {'sequence': 0, 'resolved_scope': {
            'time_from': 'legacy-basic-from', 'time_to': 'legacy-basic-to'}}},
    )
    adapter = SyntheticGmvAdapter(scope={'gmv_max_plan': {'days': ['2026-11-28']}})
    run, created = _run(gmv_job, adapter, key)
    assert created and run.pk == queued.pk and run.status == SyncRun.Status.SUCCESS
    assert adapter.scope == {'gmv_max_plan': {'days': ['2026-11-28']}}
    run.refresh_from_db()
    assert run.masked_log['runtime_budget']['resolved_scope'] == adapter.scope
    assert run.masked_log['checkpoint']['advanced'] is False


def test_gmv_duplicate_delivery_and_resume_keep_caller_key(gmv_job):
    key = "gmv-cloud583-stable-key"
    adapter = SyntheticGmvAdapter()
    first, created = _run(gmv_job, adapter, key)
    assert created and first.status == SyncRun.Status.SUCCESS
    first.refresh_from_db()
    assert first.idempotency_key == key
    first.status = SyncRun.Status.QUEUED
    first.masked_log = {**(first.masked_log or {}), "runtime_budget": {
        "pending": True, "sequence": 1, "resolved_scope": adapter.scope,
    }}
    first.save(update_fields=["status", "masked_log"])
    assert SyncCursor.objects.get(sync_job=gmv_job).cursor_key == (
        "gmv:" + hashlib.sha256(key.encode()).hexdigest()
    )

    duplicate, duplicate_created = _run(gmv_job, SyntheticGmvAdapter(), key)
    assert duplicate.pk == first.pk and not duplicate_created
    resumed, resumed_created = _run(gmv_job, SyntheticGmvAdapter(), key, sequence=1)
    assert resumed.pk == first.pk and resumed_created
    assert resumed.idempotency_key == key
