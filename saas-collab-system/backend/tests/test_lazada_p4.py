from datetime import date
from unittest.mock import patch
import pytest
from rest_framework.test import APIClient
from tests.test_lazada_native_api import context
from apps.integrations.lazada_ads_sync import sync_store
from apps.integrations.lazada_api_models import LazadaAdsState


def test_access_and_failure(context):
    actor, auth = context
    client = APIClient()
    client.force_authenticate(actor)
    url = "/api/internal/analytics/advertising/"
    params = {"platform": "lazada", "lazada_analysis": "true", "store_id": auth.store_id}
    with patch("apps.integrations.lazada_ads_sync.execute_operation", side_effect=TimeoutError) as request:
        assert client.get(url, params).status_code == 200
        request.assert_not_called()
        with pytest.raises(TimeoutError):
            sync_store(actor, auth.pk, date(2026, 12, 12))
        assert not LazadaAdsState.objects.get(store=auth.store).published
        assert client.get(url, {**params, "store_id": 999999}).status_code == 403


def test_retry_reuses_successful_page(context):
    from apps.integrations.models import LazadaApiSnapshot

    actor, auth = context
    day = date(2026, 12, 12)
    snap = LazadaApiSnapshot.objects.create(
        tenant=actor.tenant, authorization=auth, actor=actor, operation="smax_ad_overview",
        parameters={}, response={"result": {}}, status="succeeded", response_hash="a" * 64)
    with patch("apps.integrations.lazada_ads_sync.execute_operation",
               side_effect=[{"id": snap.pk, "status": "succeeded"}, TimeoutError, TimeoutError]) as request:
        for _ in range(2):
            with pytest.raises(TimeoutError):
                sync_store(actor, auth.pk, day)
        assert [c.kwargs["name"] for c in request.call_args_list] == [
            "smax_ad_overview", "smax_ad_metrics", "smax_ad_metrics"]
    state = LazadaAdsState.objects.get(store=auth.store)
    assert not state.lease and state.synced_day is None


def test_duplicate_batch_skips_remote(context):
    actor, auth = context
    day = date(2026, 12, 12)
    LazadaAdsState.objects.create(tenant=actor.tenant, store=auth.store, actor=actor,
                                  authorization=auth, synced_day=day)
    with patch("apps.integrations.lazada_ads_sync.execute_operation") as request:
        assert sync_store(actor, auth.pk, day) == 0
        request.assert_not_called()


def test_cloud_job_requires_explicit_store(context):
    from datetime import datetime
    from django.core.management import call_command
    from django.core.management.base import CommandError
    from apps.integrations.lazada_ads_sync import ZONE

    actor, auth = context
    state = LazadaAdsState.objects.create(tenant=actor.tenant, store=auth.store, actor=actor,
                                          authorization=auth)
    command = "apps.integrations.management.commands.sync_lazada_ads"
    with patch(command + ".timezone.localtime", return_value=datetime(2026, 12, 12, 2, 15, tzinfo=ZONE)), \
            patch(command + ".sync_store", return_value=0) as sync:
        with pytest.raises(CommandError):
            call_command("sync_lazada_ads", "--due")
        call_command("sync_lazada_ads", "--due", "--store", str(auth.store_id))
        sync.assert_not_called()
        state.enabled = True
        state.save()
        call_command("sync_lazada_ads", "--due", "--store", str(auth.store_id))
        sync.assert_called_once_with(actor, auth.pk, date(2026, 12, 12))


def test_analysis_reuses_only_current_campaign_periods(context):
    from apps.integrations.lazada_api_models import LazadaAdsPeriod

    actor, auth = context
    shop = {"id": auth.store_id, "campaigns": [{"campaignId": 1}], "exposed": {}, "order": {}}
    state = LazadaAdsState.objects.create(
        tenant=actor.tenant, store=auth.store, actor=actor, authorization=auth, enabled=True,
        published={"days": ["2026-12-01", "2026-12-02"], "stores": [shop]})
    for day, campaign in [(date(2026, 11, 30), 1), (date(2026, 12, 1), 1), (date(2026, 12, 2), 2)]:
        LazadaAdsPeriod.objects.create(state=state, kind="items", start=day, end=day,
                                       data={"campaignId": campaign, "rows": [], "partial": True})
    client = APIClient()
    client.force_authenticate(actor)
    with patch("apps.integrations.lazada_api_service.execute_operation") as remote:
        response = client.get("/api/internal/analytics/advertising/", {
            "platform": "lazada", "lazada_analysis": "true", "store_id": auth.store_id})
        remote.assert_not_called()
    report = response.data["data"]["report"]
    items = report["stores"][0]["exposed"]
    assert list(items) == ["2026-12-01/2026-12-01"]
    assert items["2026-12-01/2026-12-01"]["partial"]
    assert report["sync"]["status"] == "定时同步已开启"
    state.refresh_from_db()
    assert not state.published["stores"][0]["exposed"]


def test_intraday_reuses_traffic_but_separates_attribution(context):
    from types import SimpleNamespace
    from apps.integrations.lazada_ads_sync import Batch

    actor, auth = context
    day = date(2026, 12, 12)
    shop = {"campaigns": [], "order": {}, "click": {}, "sd": {}}
    state = LazadaAdsState(tenant=actor.tenant, store=auth.store, actor=actor, authorization=auth,
                           published={"stores": [shop], "today": str(day), "images": {}})
    batch = Batch(state, day, "intraday")
    zero = dict.fromkeys(("spend", "impressions", "clicks", "unitsSold", "revenue"), 0)
    overview = SimpleNamespace(response={"result": {"reportOverviewDetailDTO": zero}})
    with patch.object(batch, "overview", return_value=overview) as sd, patch.object(batch, "metric") as metric:
        metric.side_effect = lambda i, n, end, attr: (None, [0, attr if i == 6 else 1])
        batch.live()
        assert metric.call_count == 11
        sd.assert_called_once_with(1, 0, None)
    assert shop["order"]["today"]["series"]["roi"] == [None, 2]
    assert shop["click"]["today"]["series"]["roi"] == [None, 1]
    assert shop["sd"]["today"]["series"]["spend"] == [0, 0]
