from datetime import datetime
from unittest.mock import patch

import pytest
from django.core.management import call_command
from rest_framework.exceptions import ValidationError

from tests.test_lazada_native_api import context
from apps.integrations.lazada_api_models import LazadaAdsState
from apps.integrations.lazada_ads_sync import ZONE
from apps.integrations.lazada_managed import register, manual, next_slot
from apps.integrations.models import SyncJob


@pytest.fixture
def managed(context):
    actor, auth = context
    state = LazadaAdsState.objects.create(tenant=actor.tenant, store=auth.store, actor=actor,
        authorization=auth, enabled=True, intraday=True)
    job = register(state, 0)
    assert register(state, 0).pk == job.pk
    assert job.schedule_type == "cron"
    return state, job


def test_control(managed):
    state, job = managed
    now = datetime.now(ZONE).replace(hour=10, minute=0, second=0, microsecond=0)
    assert next_slot(job, now).hour == 14
    with patch("django.utils.timezone.now", return_value=now), patch(
        "apps.integrations.management.commands.sync_lazada_ads.sync_store", return_value=1) as fetch:
        SyncJob.objects.filter(pk=job.pk).update(is_enabled=False)
        call_command("sync_lazada_ads", due=True, store=state.store_id)
        fetch.assert_not_called()
        SyncJob.objects.filter(pk=job.pk).update(is_enabled=True)
        for _ in range(2):
            call_command("sync_lazada_ads", due=True, store=state.store_id)
        assert fetch.call_count == 2
        assert job.runs.filter(status="success").count() == 1


def test_missing_history_never_fetches(managed):
    state, job = managed
    with patch("apps.integrations.management.commands.sync_lazada_ads.execute_operation") as fetch:
        with pytest.raises(ValidationError):
            manual(job, state.actor, "2026-12-01")
        fetch.assert_not_called()


def test_http_control(managed):
    from rest_framework.test import APIClient
    state, job = managed
    client = APIClient()
    url = f"/api/internal/integrations/sync-jobs/{job.pk}/"
    assert client.post(url + "run/", {}, format="json").status_code in (401, 403)
    client.force_authenticate(state.actor)
    assert client.post(url + "toggle/", {"enabled": False}, format="json").status_code == 200
    assert client.post(url + "run/", {}, format="json").status_code == 400
    assert client.patch(url, {"schedule_type": "daily"}, format="json").status_code == 400
    cfg = job.integration_config
    cfg.credential_status = "configured"
    cfg.credential_id = "test-only"
    from apps.integrations.models import authorization_service_write
    with authorization_service_write():
        cfg.save()
    assert client.post(url + "toggle/", {"enabled": True}, format="json").status_code == 200
    job.refresh_from_db()
    assert job.is_enabled and job.next_run_at
    with patch("apps.integrations.views.run_readonly_sync_job.delay") as queue, patch(
        "apps.integrations.management.commands.sync_lazada_ads.sync_store", return_value=0), patch(
        "django.utils.timezone.localtime", return_value=datetime(2026, 12, 31, 11, tzinfo=ZONE)):
        assert client.post(url + "run/", {}, format="json").status_code == 200
        queue.assert_not_called()
        assert job.runs.get().skipped_count == 1
