from datetime import UTC, date, datetime
from io import StringIO
import json
from django.core.management import call_command
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from rest_framework.exceptions import ValidationError
from apps.integrations.affiliate_sync import build_plan
from apps.integrations.history_sync import create_history_batch
from apps.integrations.management.commands.plan_tiktok_affiliate_month import target_month
from apps.integrations.models import HistorySyncBatch, HistorySyncSegment, SyncJob, SyncRun, TikTokAdsAdvertiserMapping
from apps.permissions.models import Permission, Role, UserRole, DataScope
from tests.test_shopee_tiktok_finance_ingestion import _finance_scope
from tests.test_history_sync_batches import ctx, payload
from tests import test_history_sync_batches as existing
from tests.test_sync_runtime_budget import empty_delivery_broker
from tests.test_phase2_sync_framework import authenticated_client

pytestmark = pytest.mark.django_db

def _valid_affiliate_adapter(candidate, **kwargs):
    frozen = getattr(candidate, "_history_frozen", None)
    if not frozen or frozen.get("resource") != "affiliate_order":
        return None
    return SimpleNamespace(scope={"affiliate_plan": {"store_id": frozen["store_id"], "timezone": frozen["timezone"], "days": list(frozen["local_dates"])}})

@pytest.fixture
def tkctx():
    tenant, store, config, auth, job, run = _finance_scope("tiktok")
    run.delete()
    config.platform_config = {**(config.platform_config or {}), "api_type": "advertising"}
    config.save(update_fields=["platform_config"])
    user = config.created_by
    role = Role.objects.create(tenant=tenant, code="integration_admin", name="history-admin")
    role.permissions.add(*Permission.objects.filter(code__in=["integrations.history.view", "integrations.history.manage", "integrations.run_live_readonly"]))
    manage, _ = Permission.objects.get_or_create(code="integrations.manage", defaults={"name": "Integration management", "module": "integrations", "action": "manage"})
    role.permissions.add(manage)
    manage, _ = Permission.objects.get_or_create(code="integrations.manage", defaults={"name": "Integration management", "module": "integrations", "action": "manage"})
    role.permissions.add(manage)
    UserRole.objects.create(tenant=tenant, role=role, user=user)
    DataScope.objects.create(tenant=tenant, role=role, scope_type="all", config={})
    job.sync_scope = {"schedule": {"execution_budget_seconds": 480}, "query": {"mode": "incremental", "lookback_days": 1}}
    job.is_enabled = True
    job.status = "idle"
    job.save(update_fields=["sync_scope", "is_enabled", "status"])
    return user, job, role

@pytest.mark.parametrize('resource', ['sales_order','refund_return','settlement_bill'])
def test_tiktok_contiguous_bounded_frozen_scope_and_idempotency(tkctx, resource):
    user,job,_=tkctx
    job.resource_type=resource;job.save(update_fields=['resource_type'])
    original=job.sync_scope.copy()
    data=payload([job]);data.update(start_date='2026-09-01',end_date='2026-09-15')
    with patch('apps.integrations.history_sync.validate_manual_sync_job'):
        batch=create_history_batch(user,data)
        assert create_history_batch(user,data).pk==batch.pk
    segs=list(batch.segments.order_by('sequence'))
    assert len(segs)==3
    assert all(s.scope['page_size']==50 and s.scope['time_basis']=='created' for s in segs)
    assert sum(s.scope['time_to']-s.scope['time_from']+1 for s in segs)==15*86400
    assert all(s.scope['time_to']-s.scope['time_from']+1<=7*86400 for s in segs)
    assert all(b.scope['time_from']==a.scope['time_to']+1 for a,b in zip(segs,segs[1:]))
    job.refresh_from_db();assert job.sync_scope==original
    with pytest.raises(ValidationError):
        create_history_batch(user,{**data,'idempotency_key':'different'})

@pytest.mark.parametrize('resource',['advertising_report','platform_product'])
def test_tiktok_unsupported_resource_atomic(tkctx,resource):
    user,job,_=tkctx;job.resource_type=resource;job.save(update_fields=['resource_type'])
    with patch('apps.integrations.history_sync.validate_manual_sync_job'),pytest.raises(ValidationError):
        create_history_batch(user,payload([job]))
    assert not HistorySyncBatch.objects.exists()

def test_tiktok_affiliate_history_uses_store_local_days(tkctx):
    user,job,_=tkctx
    job.resource_type='affiliate_order';job.sync_scope={**job.sync_scope,'affiliate':{'snapshot_source':'orders','site':'PH'}}
    job.save(update_fields=['resource_type','sync_scope'])
    data=payload([job]);data.update(start_date='2026-09-01',end_date='2026-09-03')
    with patch('apps.integrations.history_sync.validate_manual_sync_job', side_effect=_valid_affiliate_adapter):
        batch=create_history_batch(user,data)
    segments=list(batch.segments.order_by('sequence'))
    assert len(segments)==1
    assert segments[0].scope["local_dates"]==["2026-09-01","2026-09-02","2026-09-03"]
    assert segments[0].scope["time_basis"]=="store_local_day"


def test_monthly_affiliate_calendar_uses_second_previous_full_month():
    assert target_month(date(2026, 12, 2)) == (date(2026, 10, 1), date(2026, 10, 31))
    assert target_month(date(2027, 1, 1)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert target_month(date(2028, 4, 1)) == (date(2028, 2, 1), date(2028, 2, 29))


def test_monthly_affiliate_rechecks_covered_days_without_changing_daily_job(tkctx):
    user, job, _ = tkctx
    job.resource_type = 'affiliate_order'
    job.sync_scope = {**job.sync_scope, 'affiliate': {'snapshot_source': 'orders', 'site': 'PH', 'historical_start': '2026-11-01', 'history_only_window': {'start_date': '2026-10-01', 'end_date': '2026-10-31'}}}
    job.save(update_fields=['resource_type', 'sync_scope'])
    now = datetime(2026, 12, 2, 9, tzinfo=UTC)
    with patch('django.utils.timezone.now', return_value=now), \
         patch('apps.integrations.history_sync.validate_manual_sync_job', side_effect=_valid_affiliate_adapter), \
         patch('apps.integrations.management.commands.plan_tiktok_affiliate_month.validate_manual_sync_job', side_effect=_valid_affiliate_adapter):
        old = create_history_batch(user, {**payload([job]), 'start_date': '2026-10-01', 'end_date': '2026-10-02',
                                          'idempotency_key': f'tk-affiliate-month-v1:2026-10:{job.pk}'})
        old.segments.filter(sequence=1).update(status='success')
        old.segments.filter(sequence=1).update(status='failed')
        old.status = 'running'
        old.save(update_fields=['status'])
        preview = StringIO()
        call_command('plan_tiktok_affiliate_month', tenant_id=user.tenant_id, actor_id=user.pk, stdout=preview)
        assert json.loads(preview.getvalue())['shops'][0]['status'] == 'existing_history_pending'
        assert HistorySyncBatch.objects.count() == 1
        old.status = 'failed'
        old.save(update_fields=['status'])
        first, repeat = StringIO(), StringIO()
        for out in (first, repeat):
            call_command('plan_tiktok_affiliate_month', tenant_id=user.tenant_id, actor_id=user.pk,
                         apply=True, stdout=out)
    result = json.loads(first.getvalue())['shops'][0]
    assert result['status'] == 'scheduled' and result['pending_days'] == 31
    assert json.loads(repeat.getvalue())['shops'][0]['status'] == 'existing'
    monthly = HistorySyncBatch.objects.get(pk=result['batch_id'])
    assert monthly.segments.filter(status='pending').count() == 5
    assert monthly.segments.filter(status='pending').order_by('sequence').first().scope['local_dates'][0] == '2026-10-01'
    assert monthly.task_controls.get().execution_policy['start_time'] == '20:00'
    assert SyncJob.objects.get(pk=job.pk).sync_scope == job.sync_scope

def test_tiktok_api_capability_and_job_option(tkctx):
    user,job,_=tkctx
    response=authenticated_client(user).get('/api/internal/integrations/history-batches/')
    assert response.status_code==200
    assert 'tiktok_backfill' in response.data['data']['features']
    assert any(j['id']==job.pk for j in response.data['data']['jobs'])

def test_tiktok_outbox_pause_resume(tkctx):
    existing.test_outbox_resubmits_same_key_and_pause_blocks_worker(tkctx)

def test_tiktok_permission_revocation(tkctx):
    existing.test_permission_revocation_blocks_queued_background_execution(tkctx)

def test_tiktok_history_cursor_kept_when_daily_changes(tkctx):
    existing.test_paused_history_preserves_cursor_when_editing_or_disabling_daily_job(tkctx)


def test_tiktok_budget_resume_and_daily_checkpoint_isolation(tkctx):
    existing.test_history_budget_resume_scope_and_default_checkpoint_isolation(tkctx)


def _tiktok_ads_job(tkctx, advertiser_id="123456"):
    user, job, _ = tkctx
    store = job.store_authorization.store
    mapping = TikTokAdsAdvertiserMapping.objects.create(tenant=job.tenant, store=job.store_authorization.store,
        integration_config=job.integration_config, advertiser_id=advertiser_id,
        token_id="tok_" + "1" * 32, currency="PHP", timezone="Asia/Manila")
    job.store_authorization = None
    job.resource_type = "advertising_report"
    job.ads_mapping = mapping
    job.sync_scope = {"schedule": {"execution_budget_seconds": 900},
        "query": {"mode": "range", "start_at": "2026-09-01", "end_at": "2026-09-02"}}
    job.save(update_fields=["store_authorization", "resource_type", "ads_mapping", "sync_scope"])
    return user, job, mapping


def test_tiktok_ads_history_mapping_scope_splits_completed_account_days(tkctx):
    from apps.integrations.history_sync import history_validation_job

    user, first, mapping = _tiktok_ads_job(tkctx)
    second_mapping = TikTokAdsAdvertiserMapping.objects.create(tenant=first.tenant, store=mapping.store,
        integration_config=first.integration_config, advertiser_id="654321",
        token_id="tok_" + "2" * 32, currency="PHP", timezone="Asia/Manila")
    second = SyncJob.objects.create(tenant=first.tenant, integration_config=first.integration_config,
        resource_type="advertising_report", ads_mapping=second_mapping, sync_scope=first.sync_scope.copy(),
        is_enabled=True, status="idle")
    data = {"name": "TK Ads October", "job_ids": [first.pk, second.pk], "start_date": "2026-10-01",
        "end_date": "2026-10-24", "idempotency_key": "tk-ads-history-202610"}
    now = datetime(2026, 10, 25, 12, tzinfo=UTC)
    with patch("apps.integrations.history_sync.timezone.now", return_value=now), \
         patch("apps.integrations.history_sync.validate_manual_sync_job"):
        batch = create_history_batch(user, data)
    segments = list(batch.segments.select_related("sync_job").order_by("sync_job_id", "sequence"))
    assert len(segments) == 8
    assert all(segment.sync_job.ads_mapping_id for segment in segments)
    assert all(segment.scope["report_scope"] == "AUCTION_CAMPAIGN" for segment in segments)
    for selected in (first, second):
        rows = [segment for segment in segments if segment.sync_job_id == selected.pk]
        assert len(rows) == 4
        assert all((row.scope["time_to"] - row.scope["time_from"]) < 7 * 86400 for row in rows)
        assert sum((date.fromisoformat(row.scope["history_query"]["end_at"])
                    - date.fromisoformat(row.scope["history_query"]["start_at"])).days + 1 for row in rows) == 24
        assert all(row.scope["history_query"]["end_at"] < "2026-10-25" for row in rows)
        effective = history_validation_job(selected, rows[0])
        assert effective.sync_scope["query"] == rows[0].scope["history_query"]
    first.refresh_from_db()
    assert first.sync_scope["query"]["start_at"] == "2026-09-01"


def test_tiktok_ads_history_rejects_account_local_today(tkctx):
    user, job, _ = _tiktok_ads_job(tkctx)
    data = {"name": "TK Ads today", "job_ids": [job.pk], "start_date": "2026-10-25",
        "end_date": "2026-10-25", "idempotency_key": "tk-ads-today"}
    with patch("apps.integrations.history_sync.timezone.now", return_value=datetime(2026, 10, 25, 12, tzinfo=UTC)), \
         patch("apps.integrations.history_sync.validate_manual_sync_job"), pytest.raises(ValidationError, match="已完成日期"):
        create_history_batch(user, data)
    assert not HistorySyncBatch.objects.exists()


@pytest.mark.parametrize("field,value", [("timezone", "Asia/Tokyo"), ("advertiser_id", "999999")])
def test_tiktok_ads_history_rejects_changed_frozen_mapping(tkctx, field, value):
    from apps.integrations.history_sync import history_validation_job
    user, job, mapping = _tiktok_ads_job(tkctx)
    data = {"name": "TK Ads frozen", "job_ids": [job.pk], "start_date": "2026-10-01",
        "end_date": "2026-10-02", "idempotency_key": "tk-ads-frozen"}
    now = datetime(2026, 10, 3, 12, tzinfo=UTC)
    with patch("apps.integrations.history_sync.timezone.now", return_value=now), \
         patch("apps.integrations.history_sync.validate_manual_sync_job"):
        batch = create_history_batch(user, data)
    segment = batch.segments.get()
    setattr(mapping, field, value)
    mapping.save(update_fields=[field])
    with pytest.raises(ValidationError, match="映射或时区已变化"):
        history_validation_job(job, segment)


def test_tiktok_ads_history_rejects_invalid_mapping_timezone(tkctx):
    user, job, mapping = _tiktok_ads_job(tkctx)
    mapping.timezone = "Invalid/Timezone"
    mapping.save(update_fields=["timezone"])
    data = {"name": "TK Ads invalid zone", "job_ids": [job.pk], "start_date": "2026-10-01",
        "end_date": "2026-10-02", "idempotency_key": "tk-ads-invalid-zone"}
    now = datetime(2026, 10, 3, 12, tzinfo=UTC)
    with patch("apps.integrations.history_sync.timezone.now", return_value=now), \
         patch("apps.integrations.history_sync.validate_manual_sync_job"), pytest.raises(ValidationError, match="时区无效"):
        create_history_batch(user, data)


def test_tiktok_ads_history_request_stops_after_permission_revocation(tkctx, monkeypatch):
    from apps.integrations import ads_sync
    _, job, _ = tkctx
    adapter = ads_sync.AdsSpendAdapter(job.integration_config)
    adapter.source_run = SimpleNamespace(history_segment_id=101, run_id="history-run")
    monkeypatch.setattr("apps.integrations.history_sync.history_execution_allowed", lambda segment: False)
    with pytest.raises(ads_sync.AdsExecutionStopped, match="History authorization was revoked"):
        adapter.before_request(job)


def test_tiktok_ads_history_adapter_fetches_frozen_days_not_daily_query(tkctx):
    from decimal import Decimal
    from apps.integrations import ads_sync
    from apps.integrations.history_sync import history_validation_job
    from apps.integrations.history_tiktok_ads import tiktok_ads_history_scopes
    _, job, mapping = _tiktok_ads_job(tkctx)
    scope = tiktok_ads_history_scopes(job, {"start_date": "2026-10-01", "end_date": "2026-10-02"})[0]
    effective = history_validation_job(job, SimpleNamespace(scope=scope))
    adapter = ads_sync.AdsSpendAdapter(job.integration_config)
    with patch.object(ads_sync, "validate_mapping", return_value=SimpleNamespace(pk=1)), \
         patch.object(ads_sync, "snapshot", return_value="approved"), \
         patch.object(ads_sync.pilot, "_claim_lease", return_value=("lease", 1)), \
         patch.object(ads_sync.pilot, "get_custody_backend"), \
         patch.object(ads_sync.pilot, "PlatformHttpClient"), \
         patch.object(ads_sync.pilot, "_get", return_value={"list": [{"advertiser_id": mapping.advertiser_id, "currency": "PHP", "timezone": "Asia/Manila"}]}), \
         patch("apps.integrations.tiktok_ads_oauth.account_timezone", return_value="Asia/Manila"), \
         patch.object(adapter, "before_request"), \
         patch.object(ads_sync, "collect_day", return_value=Decimal("1")) as collect:
        adapter.validate_configuration(effective)
        adapter.source_run = SimpleNamespace(masked_log={})
        page = adapter.fetch_page(job)
    assert [call.args[3].isoformat() for call in collect.call_args_list] == ["2026-10-01", "2026-10-02"]
    assert [row["date"] for row in page["records"]] == ["2026-10-01", "2026-10-02"]
    job.refresh_from_db()
    assert job.sync_scope["query"]["start_at"] == "2026-09-01"


def test_tiktok_ads_history_commit_stops_when_history_authority_missing(tkctx):
    from datetime import timedelta
    from django.utils import timezone
    from apps.integrations import ads_sync
    _, job, mapping = _tiktok_ads_job(tkctx)
    job.status = "running"
    job.lock_token = "test-run"
    job.lock_expires_at = timezone.now() + timedelta(minutes=5)
    job.save(update_fields=["status", "lock_token", "lock_expires_at"])
    adapter = ads_sync.AdsSpendAdapter(job.integration_config)
    adapter.mapping = mapping
    adapter.scope = ads_sync.resolve_scope(mapping, {"query": {"mode": "range", "start_at": "2026-10-01", "end_at": "2026-10-01"}})
    adapter.source_run = SimpleNamespace(history_segment_id=999999, run_id="test-run")
    with pytest.raises(ads_sync.AdsExecutionStopped, match="History authorization was revoked before commit"):
        adapter.persist_records(job, [{"date": "2026-10-01", "spend": "1", "currency": "PHP"}])


def test_tiktok_actual_provider_plans_are_frozen_and_drift_rejected(tkctx):
    from apps.integrations.collection_sync import collection_plan
    from apps.integrations.history_sync import validate_tiktok_history_plan
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    affiliate_dates = [f"2026-11-{day:02d}" for day in range(20, 28)]
    _, affiliate_job, _ = tkctx
    store = affiliate_job.store_authorization.store
    affiliate_plan = build_plan(affiliate_job, store, {
        "historical_start": "2025-01-01", "snapshot_source": "history-ui", "site": "PH",
        "trial_days": affiliate_dates[:7],
    }, now=now)
    assert affiliate_plan["days"] == affiliate_dates[:7]
    tail_plan = build_plan(affiliate_job, store, {
        "historical_start": "2025-01-01", "snapshot_source": "history-ui", "site": "PH",
        "trial_days": affiliate_dates[7:],
    }, now=now)
    assert tail_plan["days"] == affiliate_dates[7:]

    video_day = date(2026, 11, 28)
    video_plan = collection_plan({"actor_id": 100, "page_size": 10, "recent_days": 1}, "video_metrics", date(2026, 11, 29))
    video_plan["units"] = [video_day.isoformat()]
    for resource, plan, dates in (("affiliate_order", affiliate_plan, affiliate_dates[:7]),
                                  ("video_metrics", video_plan, [video_day.isoformat()])):
        candidate = SimpleNamespace(_history_frozen={"resource": resource, "local_dates": dates,
            "store_id": store.pk, "timezone": store.timezone, "provider_plan": plan})
        adapter = SimpleNamespace(scope={"affiliate_plan" if resource == "affiliate_order" else "collection_plan": plan})
        validate_tiktok_history_plan(adapter, candidate)
        changed = dict(plan)
        changed["days" if resource == "affiliate_order" else "units"] = ["2026-11-27"]
        adapter.scope = {"affiliate_plan" if resource == "affiliate_order" else "collection_plan": changed}
        with pytest.raises(ValidationError):
            validate_tiktok_history_plan(adapter, candidate)


def test_tiktok_history_rejects_store_or_timezone_drift():
    from apps.integrations.history_sync import history_validation_job
    store = SimpleNamespace(pk=42, timezone="Asia/Manila")
    job = SimpleNamespace(resource_type="affiliate_order", store_authorization_id=9,
        store_authorization=SimpleNamespace(store=store), sync_scope={"affiliate": {}})
    segment = SimpleNamespace(scope={"_tiktok_history_policy": "local_day_v1", "store_id": 41,
        "store_timezone": "Asia/Manila", "local_dates": ["2026-11-25"], "_frozen_adapter_plan": {}})
    with pytest.raises(ValidationError):
        history_validation_job(job, segment)


def test_tiktok_video_window_and_resume_plan_drift():
    from apps.integrations.history_sync import validate_tiktok_history_window
    from apps.integrations.sync_services import _validate_tiktok_history_resume
    from datetime import timedelta
    today = date(2026, 11, 30)
    yesterday = today - timedelta(days=1)
    validate_tiktok_history_window("video_metrics", yesterday - timedelta(days=29), yesterday, yesterday)
    validate_tiktok_history_window("video_metrics", yesterday - timedelta(days=365), yesterday, yesterday)
    with pytest.raises(ValidationError):
        validate_tiktok_history_window("video_metrics", yesterday, yesterday + timedelta(days=1), yesterday)
    plan = {"actor_id": 10, "resource": "video_metrics", "units": ["2026-11-28"], "page_size": 10}
    segment = {"_frozen_adapter_plan": plan}
    _validate_tiktok_history_resume("video_metrics", segment,
        {"collection_plan": plan}, {"collection_plan": plan})
    changed = {**plan, "units": ["2026-11-27"]}
    with pytest.raises(ValidationError):
        _validate_tiktok_history_resume("video_metrics", segment,
            {"collection_plan": changed}, {"collection_plan": plan})


def test_tiktok_unknown_store_timezone_returns_validation_error():
    from apps.integrations.history_sync import _tiktok_store_zone
    with pytest.raises(ValidationError):
        _tiktok_store_zone(SimpleNamespace(timezone="Not/A_Real_Zone"))


def test_tiktok_resume_runtime_scope_drift_rejects_before_lease(tkctx):
    from apps.integrations import sync_services
    user, job, _ = tkctx
    job.resource_type = "affiliate_order"
    job.status = "idle"
    job.save(update_fields=["resource_type", "status"])
    store = job.store_authorization.store
    plan = {"version": "affiliate-v1", "count_unit": "order", "tenant_id": job.tenant_id,
        "store_id": store.pk, "timezone": store.timezone, "snapshot_source": "ui", "site": "PH",
        "historical_start": "2025-01-01", "days": ["2026-11-28"], "new_days": [],
        "archive_next": None, "identity_retry_next": None, "pending_outside_approved_range_count": 0}
    candidate = SimpleNamespace(_history_frozen={"resource": "affiliate_order", "provider_plan": plan,
        "local_dates": plan["days"], "store_id": store.pk, "timezone": store.timezone})
    adapter = SimpleNamespace(execution_mode="live_readonly", scope={"affiliate_plan": plan},
        validate_configuration=lambda _job: None)
    batch = HistorySyncBatch.objects.create(tenant=job.tenant, created_by=user, name="resume drift",
        idempotency_key="resume-drift-batch", request_hash="a"*64, start_date=date(2026,11,28),
        end_date=date(2026,11,28), status="running")
    segment = HistorySyncBatch.objects.get(pk=batch.pk).segments.create(sync_job=job, sequence=1,
        status="queued", scope={"_tiktok_history_policy":"local_day_v1", "store_id":store.pk,
            "store_timezone":store.timezone, "local_dates":plan["days"], "_frozen_adapter_plan":plan})
    run = SyncRun.objects.create(tenant=job.tenant, sync_job=job, history_segment=segment,
        run_id="resume-drift-test-run", idempotency_key="resume-drift-test-key", status="queued",
        masked_log={"runtime_budget":{"sequence":1,"resolved_scope":{"affiliate_plan":{**plan,"days":["2026-11-27"]}}}})
    before = (job.status, job.lock_token, job.lock_expires_at)
    with patch("apps.integrations.history_sync.history_validation_job", return_value=candidate), \
         patch("apps.integrations.sync_services.require_sync_read_capability"), \
         patch("apps.integrations.history_sync.history_execution_allowed", return_value=True), \
         patch("apps.integrations.history_schedule.history_task_gate", return_value={"allowed":True}), \
         pytest.raises(ValidationError, match="续跑计划"):
        sync_services.run_sync_job(job, adapter=adapter, idempotency_key=run.idempotency_key,
            history_segment=segment, resume_sequence=1)
    job.refresh_from_db(); run.refresh_from_db(); segment.refresh_from_db()
    assert (job.status, job.lock_token, job.lock_expires_at) == before
    assert run.status == "queued"
    assert segment.status == "queued"
