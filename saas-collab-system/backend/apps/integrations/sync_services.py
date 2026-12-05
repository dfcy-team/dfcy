import hashlib
import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Event, Thread
from time import sleep as default_retry_wait
from time import monotonic, perf_counter
from billiard.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from .adapters import ProductionReadonlyAdapter, get_adapter_for_config
from .models import SyncCheckpoint, SyncCursor, SyncJob, SyncRun, SyncScheduleDispatch, WebhookEvent
from .raw_services import archive_raw_page, archive_webhook_payload
from .readonly_clients import ReadonlyConfigurationError
from .capability_gate import record_sync_source_decision, require_sync_read_capability
from .security import sanitize_payload, sanitize_text
from .sync_alerts import resolve_sync_failure_alert, upsert_sync_failure_alert
def _freeze_adapter_scope(adapter_scope):
    """Persist only approved query controls and explicit runtime continuations."""
    allowed = (
        "time_from", "time_to", "page_size", "product_full_sync", "product_order_backfill",
        "time_basis", "statuses", "_sync_policy", "_refund_daily_pilot", "start_date", "end_date",
        "report_timezone", "advertising_datasets", "affiliate_plan", "ads_mapping_id",
        "advertiser_id", "advertiser_timezone", "report_scope", "collection_plan",
        "warehouse_order_limit", "warehouse_country_code", "_tiktok_history_policy", "store_id",
        "store_timezone", "local_dates", "_frozen_adapter_plan",
        "sku_codes", "gmv_max_plan", "warehouse_id", "wb_token_profile",
        "tiktok_day_history",
        "documents",
    )
    return {
        key: adapter_scope[key]
        for key in allowed
        if isinstance(adapter_scope, dict) and key in adapter_scope
    }
def _validate_tiktok_history_resume(resource_type, segment_scope, adapter_scope, runtime_scope):
    plan_key = "affiliate_plan" if resource_type == "affiliate_order" else "collection_plan"
    expected = segment_scope.get("_frozen_adapter_plan") if isinstance(segment_scope, dict) else None
    if not isinstance(expected, dict) or not isinstance(adapter_scope, dict) or not isinstance(runtime_scope, dict):
        raise ValidationError("TikTok 历史补采续跑缺少已冻结的适配器计划。")
    if adapter_scope.get(plan_key) != expected or runtime_scope.get(plan_key) != expected:
        raise ValidationError("TikTok 历史补采续跑计划与原分段不一致。")


def _save_run(run, *, update_fields=None):
    """Framework log writers never own the concurrently acknowledged outbox."""
    if update_fields is not None and "masked_log" not in update_fields:
        run.save(update_fields=update_fields)
        return
    with transaction.atomic():
        locked = SyncRun.objects.select_for_update().get(pk=run.pk, tenant_id=run.tenant_id)
        latest = dict(locked.masked_log or {})
        patch = {key: value for key, value in (run.masked_log or {}).items()
                 if key not in {"affiliate_refresh", "affiliate_refresh_pending", "affiliate_dispatch_attempt_at"}}
        run.masked_log = {**latest, **sanitize_payload(patch)}
        run.save(update_fields=update_fields)
def calculate_backoff_seconds(retry_count, base_seconds=1, max_seconds=30):
    return min(max_seconds, base_seconds * (2**retry_count))
def _mysql_lock_error(exc):
    if not isinstance(exc, DatabaseError):
        return None
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        args = getattr(exc, "args", ())
        if args and type(args[0]) is int and args[0] in {1205, 1213}:
            return args[0]
        exc = exc.__cause__
    return None
def _database_page_retry_allowed(resource_type, cached_page, cursor_value, retries):
    if retries >= 3:
        return False
    # A video fetch collects a day internally. Without a cached result,
    # replaying it would refetch already archived provider pages.
    return resource_type != "video_metrics" or (
        cached_page is not None and cached_page[0] == cursor_value)


def _creator_rate_wait(first_seen_at, now, retry_after):
    """Return (delay, first_seen) or None after the durable 24h wait expires."""
    first_seen = first_seen_at or now.isoformat()
    try:
        started = datetime.fromisoformat(first_seen)
        if started.tzinfo is None:
            started = started.replace(tzinfo=now.tzinfo)
        if started > now:
            started, first_seen = now, now.isoformat()
        remaining = int((started + timedelta(hours=24) - now).total_seconds())
    except (TypeError, ValueError, OverflowError):
        started, first_seen = now, now.isoformat()
        remaining = 86400
    if remaining < 60:
        return None
    try:
        requested = int(retry_after) if retry_after is not None else 300
    except (TypeError, ValueError, OverflowError):
        requested = 300
    return max(60, min(max(60, requested), remaining)), first_seen
def _run_id():
    return uuid.uuid4().hex
def _lease_duration():
    return timedelta(seconds=settings.SYNC_JOB_LEASE_SECONDS)
def _has_expired_lease(sync_job, now):
    if sync_job.status != SyncJob.Status.RUNNING:
        return False
    if sync_job.lock_expires_at:
        return sync_job.lock_expires_at <= now
    if sync_job.last_run_at:
        return sync_job.last_run_at <= now - _lease_duration()
    return True
def _recover_expired_lease(sync_job, now, *, error_code="LEASE_EXPIRED", message="Sync run lease expired before completion."):
    with transaction.atomic():
        for run in SyncRun.objects.select_for_update().filter(sync_job=sync_job, status=SyncRun.Status.RUNNING):
            run.status = SyncRun.Status.FAILED
            run.finished_at = now
            run.failed_count = F("failed_count") + 1
            run.error_code = error_code
            run.masked_error_message = message
            run.masked_log = {**(run.masked_log or {}), "error": error_code.lower()}
            _save_run(run, update_fields=["status", "finished_at", "failed_count", "error_code",
                                          "masked_error_message", "masked_log"])
    sync_job.status = SyncJob.Status.FAILED
    sync_job.lock_token = ""
    sync_job.lock_expires_at = None
    sync_job.lock_heartbeat_at = now
    sync_job.save(
        update_fields=[
            "status",
            "lock_token",
            "lock_expires_at",
            "lock_heartbeat_at",
            "updated_at",
        ]
    )
    upsert_sync_failure_alert(
        sync_job,
        error_code=error_code,
        message=message,
    )
def _renew_lease(sync_job, run, not_before=None):
    now = timezone.now()
    lease_anchor = max(now, not_before) if not_before else now
    expires_at = lease_anchor + _lease_duration()
    renewed = SyncJob.objects.filter(
        pk=sync_job.pk,
        status=SyncJob.Status.RUNNING,
        lock_token=run.run_id,
        lock_expires_at__gt=now,
    ).update(
        lock_expires_at=expires_at,
        lock_heartbeat_at=now,
        updated_at=now,
    )
    if not renewed:
        raise ValidationError("Sync job run lease was lost.")
    sync_job.lock_expires_at = expires_at
    sync_job.lock_heartbeat_at = now
@contextmanager
def _lease_heartbeat(sync_job, run):
    # SQLite test transactions do not share their connection with a worker thread.
    if connection.vendor == "sqlite":
        yield
        return
    stopped = Event()
    interval = max(1, min(30, settings.SYNC_JOB_LEASE_SECONDS // 3))
    def renew_until_stopped():
        close_old_connections()
        try:
            while not stopped.wait(interval):
                try:
                    _renew_lease(sync_job, run)
                except ValidationError:
                    break
                except DatabaseError:
                    # Retry on the next tick; the caller checks ownership before writing.
                    continue
        finally:
            connections.close_all()
    heartbeat = Thread(target=renew_until_stopped, name="sync-lease-heartbeat", daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        stopped.set()
        heartbeat.join(timeout=5)
def _owns_lease(sync_job, run):
    return SyncJob.objects.filter(
        pk=sync_job.pk, status=SyncJob.Status.RUNNING,
        lock_token=run.run_id, lock_expires_at__gt=timezone.now(),
    ).exists()
def validate_manual_sync_job(sync_job, *, live_only=False):
    """Read configuration only; never fetch data or retrieve credentials."""
    if sync_job.status == SyncJob.Status.RUNNING or (
        sync_job.lock_expires_at and sync_job.lock_expires_at > timezone.now()
    ):
        raise ValidationError("任务正在运行，请勿重复提交或切换状态。")
    adapter = get_adapter_for_config(sync_job.integration_config, sync_job.resource_type)
    mode = getattr(adapter, "execution_mode", "unsupported")
    if mode not in ({"live_readonly"} if live_only else {"mock", "live_readonly"}):
        raise ValidationError("该任务不支持真实只读同步。" if live_only else "该任务没有可执行的同步适配器。")
    if mode == "live_readonly":
        authorization = sync_job.store_authorization or sync_job.warehouse_authorization
        if authorization:
            if authorization.last_error_code in {"AUTO_REFRESH_VALIDATION_PENDING", "AUTO_REFRESH_VALIDATION_FAILED"}:
                raise ValidationError("新令牌尚未通过只读验证，请先重新验证新令牌；不要重复刷新。")
            expires_at = (getattr(authorization, "expires_at", None)
                          or getattr(authorization, "oauth_expires_at", None))
            if expires_at and expires_at <= timezone.now():
                raise ValidationError("主体授权已过期，请先到店铺或仓库 API 接入刷新授权。")
            if not authorization.token_id and getattr(authorization, "provider", "") != "best_ecapi":
                raise ValidationError("主体授权缺少 Token 托管引用，请先完成授权。")
        require_sync_read_capability(sync_job, mode)
    adapter.validate_configuration(sync_job)
    from .history_sync import validate_tiktok_history_plan
    validate_tiktok_history_plan(adapter, sync_job)
    return adapter
def enqueue_sync_run(sync_job, idempotency_key=None):
    """Persist a manual queue request before publishing it to the worker."""
    now = timezone.now()
    idempotency_key = idempotency_key or uuid.uuid4().hex
    with transaction.atomic():
        locked_job = SyncJob.objects.select_for_update().get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
        if not locked_job.is_enabled or locked_job.status == SyncJob.Status.DISABLED:
            raise ValidationError("任务已停用，请先启用任务。")
        if locked_job.status == SyncJob.Status.RUNNING or (
            locked_job.lock_expires_at and locked_job.lock_expires_at > now
        ):
            raise ValidationError("任务正在运行，请勿重复提交或切换状态。")
        existing = SyncRun.objects.filter(
            tenant=locked_job.tenant,
            sync_job=locked_job,
            idempotency_key=idempotency_key,
        ).first()
        if existing:
            return existing, False
        if locked_job.resource_type == 'warehouse_order_lookup':
            from .warehouse_order_admission import warehouse_slot_available
            if not warehouse_slot_available(locked_job, idempotency_key=idempotency_key):
                raise ValidationError('WAREHOUSE_COORDINATOR_BUSY')
        from .history_schedule import blocking_runs
        if blocking_runs(SyncRun.objects.filter(
            sync_job=locked_job,
            status__in=(SyncRun.Status.QUEUED, SyncRun.Status.RUNNING),
        ), now).exists():
            raise ValidationError("任务正在排队或运行，请勿重复提交。")
        ads_log = {}
        if locked_job.ads_mapping_id and locked_job.resource_type == "advertising_report":
            from .ads_sync import resolve_scope
            ads_log = {"runtime_budget": {"resolved_scope": resolve_scope(locked_job.ads_mapping, locked_job.sync_scope)}}
        run = SyncRun.objects.create(
            tenant=locked_job.tenant,
            sync_job=locked_job,
            run_id=_run_id(),
            idempotency_key=idempotency_key,
            status=SyncRun.Status.QUEUED,
            enqueued_at=now,
            masked_log={
                **ads_log,
                "execution_mode": "live_readonly",
                "trigger_type": "manual",
                "enqueued_at": now.isoformat(),
            },
        )
    return run, True
def fail_queued_sync_run(sync_job, idempotency_key, *, error_code, message):
    if not idempotency_key:
        return None
    run = SyncRun.objects.filter(
        tenant=sync_job.tenant,
        sync_job=sync_job,
        idempotency_key=idempotency_key,
        status=SyncRun.Status.QUEUED,
    ).first()
    if not run:
        return None
    run.status = SyncRun.Status.FAILED
    run.finished_at = timezone.now()
    run.failed_count += 1
    run.error_code = error_code
    run.masked_error_message = sanitize_text(message)
    run.masked_log = sanitize_payload({**(run.masked_log or {}), "error": run.masked_error_message})
    _save_run(run, update_fields=[
        "status", "finished_at", "failed_count", "error_code", "masked_error_message", "masked_log",
    ])
    return run
def run_sync_job(sync_job, adapter=None, idempotency_key=None, retry_wait=None, dispatch=None, resume_sequence=0, history_segment=None):
    retry_wait = retry_wait or default_retry_wait
    adapter = adapter or get_adapter_for_config(sync_job.integration_config, sync_job.resource_type)
    if getattr(adapter, "execution_mode", "unsupported") not in {"mock", "live_readonly"}:
        raise ValidationError("The selected synchronization adapter is not executable.")
    require_sync_read_capability(
        sync_job, getattr(adapter, "execution_mode", "unsupported")
    )
    if history_segment:
        from .history_sync import history_validation_job
        candidate = history_validation_job(sync_job, history_segment)
        adapter.validate_configuration(candidate)
        from .history_sync import validate_tiktok_history_plan
        validate_tiktok_history_plan(adapter, candidate)
        if sync_job.resource_type in {"affiliate_order", "video_metrics"}:
            frozen = history_segment.scope
            actual = getattr(adapter, "scope", {})
            store = sync_job.store_authorization.store if sync_job.store_authorization_id else None
            dates = frozen.get("local_dates") if isinstance(frozen, dict) else None
            expected = frozen.get("_frozen_adapter_plan") if isinstance(frozen, dict) else None
            if not store or frozen.get("store_id") != store.pk or frozen.get("store_timezone") != store.timezone or not dates:
                raise ValidationError("TikTok 补采店铺身份或冻结日期无效。")
            if sync_job.resource_type == "affiliate_order":
                plan = actual.get("affiliate_plan") if isinstance(actual, dict) else None
                if not isinstance(plan, dict) or not isinstance(expected, dict) or plan != expected or plan.get("days") != dates:
                    raise ValidationError("达人补采实际计划与创建时冻结的店铺日期不一致。")
            else:
                plan = actual.get("collection_plan") if isinstance(actual, dict) else None
                if not isinstance(plan, dict) or not isinstance(expected, dict) or plan != expected or plan.get("units") != dates or len(dates) != 1:
                    raise ValidationError("视频补采实际计划与创建时冻结的单日范围不一致。")
        elif not sync_job.ads_mapping_id:
            adapter.scope = dict(history_segment.scope)
    else:
        if sync_job.resource_type == "video_metrics":
            sync_job._video_scheduled_at = dispatch.scheduled_at if dispatch else None
        if resume_sequence:
            prior = SyncRun.objects.filter(tenant_id=sync_job.tenant_id, sync_job=sync_job,
                                           idempotency_key=idempotency_key, status="queued").first()
            budget = (prior.masked_log or {}).get("runtime_budget", {}) if prior else {}
            if budget.get("sequence") == resume_sequence and isinstance(budget.get("resolved_scope"), dict):
                sync_job._frozen_sync_scope = budget["resolved_scope"]
        adapter.validate_configuration(sync_job)
    now = timezone.now()
    with transaction.atomic():
        locked_job = (
            SyncJob.objects.select_for_update(of=("self",))
            .select_related("integration_config", "tenant")
            .get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
        )
        now = timezone.now()
        if locked_job.resource_type == 'warehouse_order_lookup':
            from .warehouse_order_admission import warehouse_slot_available
            if not warehouse_slot_available(locked_job, idempotency_key=idempotency_key,
                                            dispatch_id=dispatch.pk if dispatch else None):
                raise ValidationError('WAREHOUSE_COORDINATOR_BUSY')
        if history_segment:
            from .models import HistorySyncBatch, HistorySyncSegment
            from .history_schedule import history_task_gate
            batch = HistorySyncBatch.objects.select_for_update().get(pk=history_segment.batch_id, tenant_id=locked_job.tenant_id)
            segment = HistorySyncSegment.objects.select_for_update().get(pk=history_segment.pk, sync_job=locked_job, batch=batch)
            if batch.status != "running" or not history_task_gate(batch, locked_job.pk, now)["allowed"]:
                return SyncRun.objects.get(sync_job=locked_job, idempotency_key=idempotency_key), False
            from .history_sync import history_execution_allowed
            from .history_schedule import pause_for_permission
            if not history_execution_allowed(segment):
                pause_for_permission(segment)
                return SyncRun.objects.get(sync_job=locked_job, idempotency_key=idempotency_key), False
            if segment.status not in {"queued", "running"}:
                raise ValidationError("历史补采分段不处于可执行状态。")
        if not locked_job.is_enabled or locked_job.status == SyncJob.Status.DISABLED:
            raise ValidationError("任务已停用，不能执行同步。")
        selected_capability = require_sync_read_capability(
            locked_job,
            getattr(adapter, "execution_mode", "unsupported"),
            lock=True,
        )
        if _has_expired_lease(locked_job, now):
            _recover_expired_lease(locked_job, now)
        if dispatch:
            locked_dispatch = SyncScheduleDispatch.objects.select_for_update().get(
                pk=dispatch.pk, sync_job=locked_job,
            )
            if locked_dispatch.status != "running":
                raise ValidationError("派发已终止或已创建执行，不能重复执行。")

        creator_job = locked_job.resource_type == "creator_profile"
        if creator_job and not idempotency_key:
            idempotency_key = uuid.uuid4().hex
        creator_existing = None
        if creator_job:
            creator_existing = SyncRun.objects.select_for_update().filter(
                tenant=locked_job.tenant, sync_job=locked_job, idempotency_key=idempotency_key).first()
            if creator_existing and creator_existing.history_segment_id != (history_segment.pk if history_segment else None):
                raise ValidationError("历史补采运行关联不一致。")
            if creator_existing and creator_existing.status != SyncRun.Status.QUEUED:
                return creator_existing, False
            creator_continuation = ((creator_existing.masked_log or {}).get("runtime_budget") or {}) if creator_existing else {}
            if resume_sequence and creator_existing is None:
                raise ValidationError("续跑对应的运行记录不存在，不能创建新执行。")
            if int(creator_continuation.get("sequence", 0)) != resume_sequence:
                return creator_existing, False
        creator_cursor_key = "creator:" + hashlib.sha256(idempotency_key.encode()).hexdigest() if creator_job else None
        # Preserve legacy queued slices before creating any new cursor. Stale
        # deliveries must not leave an empty versioned cursor behind.
        if (creator_job and not history_segment and resume_sequence and creator_existing
                and not SyncCursor.objects.filter(tenant=locked_job.tenant, sync_job=locked_job,
                    cursor_key=creator_cursor_key).exists()
                and SyncCursor.objects.filter(tenant=locked_job.tenant, sync_job=locked_job, cursor_key="default").exists()):
            creator_cursor_key = "default"
        document_job = locked_job.resource_type in {"warehouse_inbound_documents", "warehouse_platform_shipments"}
        gmv_job = locked_job.resource_type == "gmv_max_report"
        checkpoint = None if history_segment or creator_job or gmv_job or document_job else SyncCheckpoint.objects.filter(tenant=locked_job.tenant, sync_job=locked_job).first()
        checkpoint_cursor = (checkpoint.cursor_json or {}).get("default", "") if checkpoint else ""
        cursor, _created = SyncCursor.objects.get_or_create(
            tenant=locked_job.tenant,
            sync_job=locked_job,
            cursor_key=(f"history:{history_segment.pk}" if history_segment else
                        creator_cursor_key if creator_job else
                        "gmv:" + hashlib.sha256(str(idempotency_key or f"{locked_job.id}:initial").encode()).hexdigest() if gmv_job else "default"),
            defaults={"cursor_value": str(checkpoint_cursor or "")},
        )
        idempotency_key = idempotency_key or f"{locked_job.id}:{cursor.cursor_value or 'initial'}"
        existing = creator_existing if creator_job else SyncRun.objects.select_for_update().filter(
            tenant=locked_job.tenant,
            sync_job=locked_job,
            idempotency_key=idempotency_key,
        ).first()
        if existing and existing.history_segment_id != (history_segment.pk if history_segment else None):
            raise ValidationError("历史补采运行关联不一致。")
        if existing and existing.status != SyncRun.Status.QUEUED:
            return existing, False
        continuation = (existing.masked_log or {}).get("runtime_budget", {}) if existing else {}
        if resume_sequence and existing is None:
            raise ValidationError("续跑对应的运行记录不存在，不能创建新执行。")
        if int(continuation.get("sequence", 0)) != resume_sequence:
            return existing, False
        if resume_sequence and not isinstance(continuation.get("resolved_scope"), dict):
            raise ValidationError("续跑缺少已保存的查询范围，请检查原运行记录。")
        if resume_sequence and history_segment and locked_job.resource_type in {"affiliate_order", "video_metrics"}:
            _validate_tiktok_history_resume(locked_job.resource_type, segment.scope,
                getattr(adapter, "scope", {}), continuation.get("resolved_scope"))
        from .history_schedule import blocking_runs
        if blocking_runs(locked_job.runs.filter(status=SyncRun.Status.QUEUED), now).exclude(pk=existing.pk if existing else None).exists():
            raise ValidationError("任务正在排队或等待续跑，请勿创建其他执行。")
        if dispatch and locked_dispatch.sync_run_id not in (None, existing.pk if existing else None):
            raise ValidationError("派发已关联其他执行，不能重复执行。")
        run_id = existing.run_id if existing else _run_id()
        lease_expires_at = now + _lease_duration()
        acquired = SyncJob.objects.filter(
            pk=locked_job.pk,
            is_enabled=True,
            status__in=(SyncJob.Status.IDLE, SyncJob.Status.FAILED),
        ).update(
            status=SyncJob.Status.RUNNING,
            last_run_at=now,
            lock_token=run_id,
            lock_acquired_at=now,
            lock_expires_at=lease_expires_at,
            lock_heartbeat_at=now,
            updated_at=now,
        )
        if not acquired:
            raise ValidationError("Sync job already has an active run.")
        run_log = {
            **((existing.masked_log or {}) if existing else {}),
            "execution_mode": "live_readonly" if adapter.execution_mode == "live_readonly" else "simulation",
            "trigger_type": "history" if history_segment else "scheduled" if dispatch else "manual",
            **({"scheduled_at": dispatch.scheduled_at.isoformat(),
                "enqueued_at": dispatch.enqueued_at.isoformat() if dispatch.enqueued_at else None,
                "schedule_snapshot": dispatch.schedule_snapshot} if dispatch else {}),
        }
        if run_log.get("renewal_wait", {}).get("active"):
            run_log["renewal_wait"] = {**run_log["renewal_wait"], "active": False, "resolved_at": now.isoformat()}
        if existing:
            run = existing
            run.status = SyncRun.Status.RUNNING
            run.started_at = run.started_at or now
            run.finished_at = None
            run.error_code = ""
            run.masked_error_message = ""
            run.masked_log = run_log
            _save_run(run, update_fields=[
                "status", "started_at", "finished_at", "error_code", "masked_error_message", "masked_log",
            ])
        else:
            run = SyncRun.objects.create(
                tenant=locked_job.tenant,
                sync_job=locked_job,
                history_segment=history_segment,
                run_id=run_id,
                idempotency_key=idempotency_key,
                status=SyncRun.Status.RUNNING,
                enqueued_at=dispatch.enqueued_at if dispatch else now,
                started_at=now,
                masked_log=run_log,
            )
        if dispatch:
            dispatch.sync_run = run
            dispatch.save(update_fields=["sync_run"])
        record_sync_source_decision(locked_job, run, selected_capability)
        locked_job.refresh_from_db()
        if history_segment:
            segment.status = "running"
            segment.save(update_fields=["status"])
    sync_job = locked_job
    adapter.bind_run(run)
    rejected_auth_token = None
    if sync_job.resource_type == "inventory_snapshot" and sync_job.warehouse_authorization_id:
        authorization = getattr(adapter, "warehouse_authorization", None) or sync_job.warehouse_authorization
        rejected_auth_token = authorization.token_id

    schedule = (sync_job.sync_scope or {}).get("schedule", {})
    budget_seconds = 240 if history_segment else int(schedule.get("execution_budget_seconds") or 0)
    if sync_job.resource_type == "warehouse_order_lookup" and "execution_budget_seconds" not in schedule:
        budget_seconds = 240
    if sync_job.resource_type == "advertising_report" and not sync_job.ads_mapping_id and not budget_seconds:
        budget_seconds = 240
    if (sync_job.resource_type == "platform_product" and sync_job.integration_config.platform == "shopee"
            and getattr(adapter, "scope", {}).get("product_order_backfill", "catalog_and_order_missing") != "catalog_only"
            and not budget_seconds):
        # Missing-ID reconciliation is finite but can span many products.
        # Reuse the durable continuation contract rather than monopolizing a worker.
        budget_seconds = 240
    budget_seconds = max(60, min(budget_seconds, 720)) if budget_seconds else 0
    runtime_budget = dict((run.masked_log or {}).get("runtime_budget") or {})
    # A resumed provider cursor must address the identical query window, even
    # when the continuation starts after midnight or the policy was refreshed.
    if not (history_segment and sync_job.resource_type in {"affiliate_order", "video_metrics"}) and (resume_sequence or (sync_job.resource_type == "advertising_report" and sync_job.ads_mapping_id and runtime_budget.get("resolved_scope"))):
        frozen_scope = runtime_budget.get("resolved_scope")
        if hasattr(adapter, "scope"):
            adapter.scope = dict(frozen_scope)
    if sync_job.resource_type == "advertising_report" and sync_job.ads_mapping_id and dispatch and dispatch.schedule_snapshot.get("ads_scope"):
        adapter.scope = dict(dispatch.schedule_snapshot["ads_scope"])
    adapter_scope = getattr(adapter, "scope", {})
    # Live clients expose only these provider-neutral query controls. Never
    # archive arbitrary adapter fields (which could contain credentials).
    frozen_query = _freeze_adapter_scope(adapter_scope)
    runtime_budget.update({
        "sequence": resume_sequence, "pending": False,
        "budget_seconds": budget_seconds, "slice_started_at": now.isoformat(),
        "resolved_scope": frozen_query,
    })
    run.masked_log = sanitize_payload({**(run.masked_log or {}), "runtime_budget": runtime_budget,
                                      **({"sync_policy": frozen_query["_sync_policy"]} if "_sync_policy" in frozen_query else {})})
    _save_run(run, update_fields=["masked_log"])
    slice_deadline = monotonic() + budget_seconds if budget_seconds else None
    # Record the actual resolved query, not the mutable job policy. This is
    # diagnostic evidence only: cursor exhaustion does not certify coverage.
    decision_source = None
    if getattr(adapter, "execution_mode", "") == "live_readonly":
        scope = getattr(adapter, "scope", {})
        decision_source = {
            "version": "decision-source-v1",
            "resource_type": sync_job.resource_type,
            "platform": sync_job.integration_config.platform,
            "time_from": scope.get("time_from"),
            "time_to": scope.get("time_to"),
            "started_from_initial_cursor": not bool(cursor.cursor_value),
            "coverage_certified": False,
        }
        previous_source = (run.masked_log or {}).get("decision_source")
        if sync_job.resource_type == "inventory_snapshot" and previous_source:
            decision_source["started_from_initial_cursor"] = all(
                previous_source.get(field) == decision_source[field]
                for field in ("resource_type", "platform", "time_from", "time_to")
            ) and previous_source.get("started_from_initial_cursor") is True
        run.masked_log = sanitize_payload({**(run.masked_log or {}), "decision_source": decision_source})
        _save_run(run, update_fields=["masked_log"])

    from .credential_coordination import job_refresh_wait, request_rejected_inventory_refresh, wait_metadata

    last_retry_error = ""
    cached_page = None
    database_page_retries = 0
    while True:
        try:
            _renew_lease(sync_job, run)
            if job_refresh_wait(sync_job):
                waiting = wait_metadata((run.masked_log or {}).get("renewal_wait"))
                if waiting is not None:
                    with transaction.atomic():
                        run.masked_log = {**(run.masked_log or {}), "renewal_wait": waiting}
                        _yield_sync_slice(sync_job, run, credential_wait=True)
                    return run, True
            previous_cursor = cursor.cursor_value
            if cached_page is None:
                if history_segment:
                    from .history_schedule import history_task_gate
                    from .history_sync import history_execution_allowed
                    live_batch = history_segment.batch.__class__.objects.get(pk=history_segment.batch_id)
                    gate = history_task_gate(live_batch, sync_job.pk)
                    if not history_execution_allowed(history_segment):
                        from .history_schedule import pause_for_permission
                        pause_for_permission(history_segment)
                        gate.update(allowed=False, state="paused", next_eligible_at=None)
                    if live_batch.status != "running" or not gate["allowed"]:
                        with transaction.atomic():
                            _yield_sync_slice(sync_job, run, history_wait=gate)
                        return run, True
                if (history_segment and sync_job.integration_config.platform == "shopee"
                        and isinstance(adapter, ProductionReadonlyAdapter)
                        and sync_job.resource_type in {"refund_return", "settlement_bill"}
                        and isinstance(getattr(adapter, "scope", None), dict)):
                    adapter.scope["_history_details"] = True
                    adapter.scope["_detail_state"] = cursor.detail_state or {}
                fetch_started = perf_counter()
                with _lease_heartbeat(sync_job, run):
                    page = adapter.fetch_page(sync_job, previous_cursor)
                runtime_budget["last_fetch_seconds"] = round(max(0, perf_counter() - fetch_started), 3)
                cached_page = (previous_cursor, page)
            else:
                page = cached_page[1]
            _renew_lease(sync_job, run)
            with _lease_heartbeat(sync_job, run), transaction.atomic():
                raw_page = {**page, "records": page.get("raw_records", page.get("records", []))}
                envelope = archive_raw_page(sync_job, run, adapter, previous_cursor, raw_page)
                adapter.page_raw_ref = getattr(envelope, "raw_ref", "")
                adapter.page_raw_envelope_id = getattr(envelope, "pk", None)
                records = page.get("records", [])
                if sync_job.resource_type == "affiliate_order":
                    isolated_count = len(page.get("raw_records", records)) - len(records)
                    run.fetched_count += isolated_count
                    run.failed_count += isolated_count
                normalized_records = []
                for raw_record in records:
                    run.fetched_count += 1
                    normalized = adapter.normalize_record(raw_record)
                    if not adapter.validate_record(normalized):
                        if history_segment:
                            raise ValidationError("历史补采发现不符合数据合同的记录；本页未提交，请检查运行记录后重试。")
                        run.failed_count += 1
                        continue
                    normalized_records.append(normalized)
                persist_records = getattr(adapter, "persist_records", None)
                if sync_job.resource_type in {"platform_product", "sales_order"}:
                    # Stable cross-page locking order reduces reversed row-lock
                    # acquisition without changing page atomicity or cursors.
                    normalized_records.sort(key=lambda record: (
                        str(record.get("store_id") or ""),
                        str(record.get("source_order_id") or record.get("platform_product_id") or ""),
                        str(record.get("platform_variant_id") or ""),
                    ))
                if callable(persist_records):
                    results = list(persist_records(sync_job, normalized_records))
                    if len(results) != len(normalized_records):
                        raise ValidationError("Batch persistence returned an invalid result count.")
                else:
                    results = [
                        adapter.persist_record(sync_job, normalized)
                        for normalized in normalized_records
                    ]
                for result in results:
                    if result.get("action") == "created":
                        run.created_count += 1
                    elif result.get("action") == "updated":
                        run.updated_count += 1
                    elif result.get("action") == "quarantined":
                        run.failed_count += 1
                    else:
                        run.skipped_count += 1
                after_page_persist = getattr(adapter, "after_page_persist", None)
                if callable(after_page_persist):
                    after_page_persist(sync_job, page, results)
                if hasattr(adapter, "page_quarantine_audit"):
                    audit = dict((run.masked_log or {}).get("affiliate_identity_quarantine") or {})
                    audit[page["day"]] = adapter.page_quarantine_audit
                    run.masked_log = {**(run.masked_log or {}), "affiliate_identity_quarantine": audit}
                cursor.cursor_value = adapter.get_next_cursor(page)
                if "detail_state" in page:
                    detail_state = page["detail_state"]
                    if not isinstance(detail_state, dict) or len(json.dumps(detail_state)) > 131072:
                        raise ValidationError("详情分页断点格式或大小无效，本页未提交。")
                    cursor.detail_state = detail_state
                cursor.save(update_fields=["cursor_value", "detail_state", "updated_at"])
                runtime_budget["last_page_committed_at"] = timezone.now().isoformat()
                if isinstance(page.get("detail_progress"), dict):
                    runtime_budget["detail_progress"] = {
                        key: value for key, value in page["detail_progress"].items()
                        if key in {"completed_in_page", "remaining_in_page", "requests_in_slice"} and type(value) is int
                    }
                run.masked_log = {**(run.masked_log or {}), "runtime_budget": dict(runtime_budget)}
                if adapter.should_continue(page, previous_cursor):
                    _save_run(run,
                        update_fields=[
                            "fetched_count",
                            "created_count",
                            "updated_count",
                            "skipped_count",
                            "failed_count",
                            "masked_log",
                        ]
                    )
                    gate = None
                    if history_segment:
                        from .history_schedule import history_task_gate
                        live_batch = history_segment.batch.__class__.objects.get(pk=history_segment.batch_id)
                        gate = history_task_gate(live_batch, sync_job.pk)
                        if live_batch.status != "running":
                            gate.update(allowed=False, state="paused", next_eligible_at=None)
                    if (gate and not gate["allowed"]) or (slice_deadline is not None and monotonic() >= slice_deadline):
                        # Cursor, page writes, counts, and the durable continuation
                        # are committed together before this process is released.
                        _yield_sync_slice(sync_job, run, history_wait=gate if gate and not gate["allowed"] else None)
                        return run, True
                    cached_page, database_page_retries = None, 0
                    continue
                finalize_run = getattr(adapter, "finalize_run", None)
                if callable(finalize_run):
                    finalize_run(sync_job)
                warehouse_outcome = adapter.completion_outcome(sync_job) if sync_job.resource_type == "warehouse_order_lookup" else {}
                warehouse_incomplete = bool(warehouse_outcome.get("failed"))
                run.status = SyncRun.Status.FAILED if warehouse_incomplete else SyncRun.Status.SUCCESS
                run.finished_at = timezone.now()
                run.error_code = warehouse_outcome.get("error_code", "") if warehouse_incomplete else ""
                run.masked_error_message = sanitize_text(warehouse_outcome.get("message", "")) if warehouse_incomplete else ""
                global_partial_identity = bool(getattr(adapter, "has_pending_identity", False))
                partial_identity = bool(getattr(adapter, "scope_pending_identity", False)) if history_segment else global_partial_identity
                if partial_identity:
                    run.status = SyncRun.Status.FAILED
                    run.error_code = "AFFILIATE_IDENTITY_PARTIAL"
                    run.masked_error_message = "有效记录已提交；身份隔离记录待核验并整日重采。"
                    outside = (getattr(adapter, "scope", {}).get("affiliate_plan") or {}).get("pending_outside_approved_range_count", 0)
                    if outside:
                        run.masked_error_message = "有效记录已提交；部分隔离日期早于批准起点，已保留，须重新批准后重采。"
                        run.masked_log = {**(run.masked_log or {}), "affiliate_pending_outside_approved_range_count": outside}
                document_job = sync_job.resource_type in {"warehouse_inbound_documents", "warehouse_platform_shipments"}
                if not history_segment and not partial_identity and not warehouse_incomplete and not gmv_job and not document_job:
                    checkpoint, _checkpoint_created = SyncCheckpoint.objects.select_for_update().get_or_create(
                        tenant=sync_job.tenant, sync_job=sync_job, defaults={"version": 0},
                    )
                    checkpoint.cursor_json = {"default": cursor.cursor_value}
                    checkpoint.watermark_utc = run.finished_at
                    checkpoint.last_success_run = run
                    checkpoint.version += 1
                    checkpoint.save(update_fields=[
                        "cursor_json", "watermark_utc", "last_success_run", "version", "updated_at",
                    ])
                raw_evidence = list(
                    run.raw_envelopes.order_by("sequence").values("raw_ref", "payload_hash")
                )
                run.masked_log = sanitize_payload(
                    {
                        **(run.masked_log or {}),
                        "fetched": run.fetched_count,
                        "last_page_record_keys": sorted(records[0]) if records and isinstance(records[0], dict) else [],
                        "retry_count": run.retry_count,
                        "last_retry_error": last_retry_error,
                        "checkpoint": {"version": checkpoint.version if checkpoint else None, "advanced": not bool(history_segment) and not partial_identity and not warehouse_incomplete and not gmv_job and not document_job},
                        "raw_evidence": raw_evidence,
                        **({"decision_source": {
                            **decision_source,
                            "ended_without_cursor": not bool(cursor.cursor_value),
                            "all_records_valid": run.failed_count == 0,
                        }} if decision_source else {}),
                    }
                )
                run.masked_log["runtime_budget"] = {
                    **runtime_budget, "pending": False, "completed_at": run.finished_at.isoformat(),
                }
                sync_job.status = SyncJob.Status.FAILED if partial_identity or warehouse_incomplete else SyncJob.Status.IDLE
                sync_job.lock_token = ""
                sync_job.lock_expires_at = None
                sync_job.lock_heartbeat_at = timezone.now()
                sync_job.save(
                    update_fields=[
                        "status",
                        "lock_token",
                        "lock_expires_at",
                        "lock_heartbeat_at",
                        "updated_at",
                    ]
                )
                _save_run(run)
                after_success = getattr(adapter, "after_run_success", None)
                if run.status == SyncRun.Status.SUCCESS and callable(after_success):
                    after_success(sync_job)
                if run.status == SyncRun.Status.SUCCESS and sync_job.resource_type == SyncJob.ResourceType.INVENTORY_SNAPSHOT:
                    from apps.commerce.inventory_batch_tasks import enqueue_after_complete_run
                    enqueue_after_complete_run(run)
                if partial_identity or warehouse_incomplete:
                    upsert_sync_failure_alert(sync_job, sync_run=run)
                elif not global_partial_identity:
                    resolve_sync_failure_alert(sync_job, run)
                if sync_job.ads_mapping_id:
                    adapter.release()
                return run, True
        except Exception as exc:
            if sync_job.ads_mapping_id:
                adapter.release()
                cached_page = None  # Retrying an Ads window must acquire a new tenant lease.
            if not _owns_lease(sync_job, run):
                raise ValidationError("Sync job run lease was lost.") from exc
            cursor.refresh_from_db()
            run.refresh_from_db()
            sync_job.refresh_from_db()
            from apps.influencers.tiktok_shop_dataset import DatasetError
            if (sync_job.resource_type == "video_metrics" and isinstance(exc, DatasetError)
                    and str(exc) == "video_data_not_yet_available"):
                with transaction.atomic():
                    locked_job = SyncJob.objects.select_for_update().get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
                    if not _owns_lease(locked_job, run):
                        raise ValidationError("Sync job run lease was lost.") from exc
                    _yield_sync_slice(locked_job, run, video_data_wait=True)
                return run, True
            # MySQL lock waits can happen after a video day has already archived
            # provider pages. Preserve that day cursor and resume the same run.
            lock_error = _mysql_lock_error(exc)
            if sync_job.resource_type == "video_metrics" and lock_error in {1205, 1213}:
                existing_budget = (run.masked_log or {}).get("runtime_budget") or {}
                wait_state = _creator_rate_wait(
                    existing_budget.get("video_lock_first_seen_at"), timezone.now(), 120,
                )
                with transaction.atomic():
                    locked_job = SyncJob.objects.select_for_update().get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
                    if not _owns_lease(locked_job, run):
                        raise ValidationError("Sync job run lease was lost.") from exc
                    if wait_state is None:
                        run.error_code = "VIDEO_LOCK_WAIT_TIMEOUT"
                        run.masked_error_message = "MySQL lock contention persisted beyond 24 hours."
                        run.status = SyncRun.Status.FAILED
                        run.failed_count += 1
                        run.finished_at = timezone.now()
                        run.masked_log = sanitize_payload({**(run.masked_log or {}), "video_lock_wait": {
                            "expired": True, "mysql_error": lock_error, "max_wait_seconds": 86400,
                        }})
                        locked_job.status = SyncJob.Status.FAILED
                        locked_job.lock_token = ""
                        locked_job.lock_expires_at = None
                        locked_job.lock_heartbeat_at = timezone.now()
                        locked_job.save(update_fields=["status", "lock_token", "lock_expires_at", "lock_heartbeat_at", "updated_at"])
                        _save_run(run)
                        upsert_sync_failure_alert(locked_job, sync_run=run)
                        return run, True
                    retry_after, first_seen_at = wait_state
                    run.masked_log = sanitize_payload({**(run.masked_log or {}), "video_lock_wait": {
                        "retry_after_seconds": retry_after, "mysql_error": lock_error, "max_wait_seconds": 86400,
                    }})
                    _yield_sync_slice(locked_job, run, retry_after=retry_after,
                                      mysql_lock_first_seen_at=first_seen_at)
                return run, True
            # A TikTok shared app/search cooldown is a durable pause, not a
            # failed page attempt. Keep the current cursor and receipts intact
            # and let the scheduler resume after the provider's cooldown.
            from .oauth_errors import OAUTH_RATE_LIMITED, OAuthFlowError
            if (sync_job.resource_type == "creator_profile" and isinstance(exc, OAuthFlowError)
                    and exc.controlled_code == OAUTH_RATE_LIMITED):
                existing_budget = (run.masked_log or {}).get("runtime_budget") or {}
                wait_state = _creator_rate_wait(
                    existing_budget.get("creator_rate_limit_first_seen_at"), timezone.now(),
                    getattr(exc, "retry_after", None),
                )
                with transaction.atomic():
                    locked_job = SyncJob.objects.select_for_update().get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
                    if not _owns_lease(locked_job, run):
                        raise ValidationError("Sync job run lease was lost.") from exc
                    if wait_state is None:
                        run.error_code = "CREATOR_SHARED_RATE_LIMIT_TIMEOUT"
                        run.masked_error_message = "TikTok Creator shared rate limit persisted beyond 24 hours."
                        run.status = SyncRun.Status.FAILED
                        run.failed_count += 1
                        run.finished_at = timezone.now()
                        run.masked_log = sanitize_payload({**(run.masked_log or {}), "creator_shared_cooldown": {
                            "expired": True, "max_wait_seconds": 86400,
                        }})
                        locked_job.status = SyncJob.Status.FAILED
                        locked_job.lock_token = ""
                        locked_job.lock_expires_at = None
                        locked_job.lock_heartbeat_at = timezone.now()
                        locked_job.save(update_fields=["status", "lock_token", "lock_expires_at", "lock_heartbeat_at", "updated_at"])
                        _save_run(run)
                        upsert_sync_failure_alert(locked_job, sync_run=run)
                        return run, True
                    retry_after, first_seen_at = wait_state
                    run.masked_log = sanitize_payload({
                        **(run.masked_log or {}),
                        "creator_shared_cooldown": {"retry_after_seconds": retry_after, "max_wait_seconds": 86400},
                    })
                    _yield_sync_slice(locked_job, run, retry_after=retry_after, creator_rate_first_seen_at=first_seen_at)
                return run, True
            ads_contention = False
            ads_stopped = False
            if sync_job.ads_mapping_id:
                from .ads_sync import AdsExecutionStopped, AdsLeaseBusy, lease_wait_metadata
                ads_contention = isinstance(exc, AdsLeaseBusy)
                ads_stopped = isinstance(exc, AdsExecutionStopped)
                if ads_contention:
                    wait = lease_wait_metadata((run.masked_log or {}).get("ads_lease_wait"))
                    if wait is not None:
                        with transaction.atomic():
                            SyncJob.objects.select_for_update().get(pk=sync_job.pk, tenant_id=sync_job.tenant_id)
                            run.masked_log = {**(run.masked_log or {}), "ads_lease_wait": wait}
                            _yield_sync_slice(sync_job, run, ads_lease_wait=True)
                        return run, True
                    run.masked_log = {**(run.masked_log or {}), "ads_lease_wait": {
                        **((run.masked_log or {}).get("ads_lease_wait") or {}),
                        "active": False, "timed_out_at": timezone.now().isoformat()}}
            if request_rejected_inventory_refresh(sync_job, run, exc, rejected_auth_token):
                with transaction.atomic():
                    run.masked_log = {**(run.masked_log or {}), "renewal_wait": wait_metadata()}
                    _yield_sync_slice(sync_job, run, credential_wait=True)
                return run, True
            gmv_failure = None
            if sync_job.resource_type == 'gmv_max_report':
                from .gmv_max_errors import failure_metadata
                gmv_failure = failure_metadata(exc)
                if gmv_failure:
                    run.masked_log = {**(run.masked_log or {}), 'gmv_max_failure': gmv_failure}
            configuration_error = isinstance(exc, ReadonlyConfigurationError)
            lock_error = _mysql_lock_error(exc)
            last_retry_error = ("数据库死锁，正在按原分页断点有限重试。" if lock_error == 1213 else
                                "数据库锁等待超时，正在按原分页断点有限重试。" if lock_error == 1205 else sanitize_text(
                " ".join(str(item) for item in exc.detail) if configuration_error else str(exc)
            ))
            if not lock_error or not cached_page or cached_page[0] != cursor.cursor_value:
                cached_page = None
            timed_out = isinstance(exc, SoftTimeLimitExceeded)
            retry_available = _database_page_retry_allowed(
                sync_job.resource_type, cached_page, cursor.cursor_value, database_page_retries
            ) if lock_error else run.retry_count < sync_job.max_retry_count
            if not ads_contention and not ads_stopped and not configuration_error and not timed_out and not gmv_failure and retry_available:
                with transaction.atomic():
                    delay_seconds = calculate_backoff_seconds(
                        database_page_retries if lock_error else run.retry_count,
                        base_seconds=sync_job.backoff_base_seconds,
                    )
                    run.retry_count += 1
                    if lock_error:
                        database_page_retries += 1
                    run.error_code = "MYSQL_LOCK_RETRY" if lock_error else "RETRYABLE_ERROR"
                    run.masked_error_message = last_retry_error
                    run.masked_log = sanitize_payload(
                        {
                            **(run.masked_log or {}),
                            "retry_count": run.retry_count,
                            "retry_delay_seconds": delay_seconds,
                            "error": last_retry_error,
                            **({"mysql_lock_error": lock_error, "database_page_retries": database_page_retries} if lock_error else {}),
                        }
                    )
                    next_retry_at = timezone.now() + timedelta(seconds=delay_seconds)
                    run.masked_log["next_retry_at"] = next_retry_at.isoformat()
                    _renew_lease(sync_job, run, not_before=next_retry_at)
                    _save_run(run,
                        update_fields=[
                            "retry_count",
                            "error_code",
                            "masked_error_message",
                            "masked_log",
                        ]
                    )
                retry_wait(delay_seconds)
                cursor.refresh_from_db()
                run.refresh_from_db()
                sync_job.refresh_from_db()
                continue
            with transaction.atomic():
                run.error_code = "ADS_LEASE_WAIT_TIMEOUT" if ads_contention else "ADS_SYNC_STOPPED" if ads_stopped else "RUN_TIMEOUT" if timed_out else "SYNC_CONFIGURATION_MISSING" if configuration_error else "MYSQL_LOCK_RETRY_EXHAUSTED" if lock_error else "MAX_RETRY_EXCEEDED"
                if gmv_failure:
                    run.error_code = 'gmv_max_' + gmv_failure['category']
                run.masked_error_message = last_retry_error
                run.status = SyncRun.Status.FAILED
                run.failed_count += 1
                run.finished_at = timezone.now()
                run.masked_log = sanitize_payload(
                    {
                        **(run.masked_log or {}),
                        "retry_count": run.retry_count,
                        "error": last_retry_error,
                    }
                )
                sync_job.status = SyncJob.Status.FAILED
                sync_job.lock_token = ""
                sync_job.lock_expires_at = None
                sync_job.lock_heartbeat_at = timezone.now()
                sync_job.save(
                    update_fields=[
                        "status",
                        "lock_token",
                        "lock_expires_at",
                        "lock_heartbeat_at",
                        "updated_at",
                    ]
                )
                _save_run(run)
                upsert_sync_failure_alert(sync_job, sync_run=run)
            return run, True
def _yield_sync_slice(sync_job, run, *, credential_wait=False, history_wait=None, ads_lease_wait=False, video_data_wait=False, retry_after=None, creator_rate_first_seen_at=None, mysql_lock_first_seen_at=None):
    """Called inside the page transaction; completion watermark stays unchanged."""
    if not _owns_lease(sync_job, run):
        raise ValidationError("Sync job run lease was lost.")
    now = timezone.now()
    budget = dict((run.masked_log or {}).get("runtime_budget") or {})
    budget.update({
        "sequence": int(budget.get("sequence", 0)) + 1,
        "pending": True, "ready_at": (now + timedelta(seconds=retry_after if retry_after is not None else 3600 if video_data_wait else 60)).isoformat(),
        "submitted_at": None,
        **({} if ads_lease_wait or video_data_wait or creator_rate_first_seen_at is not None or mysql_lock_first_seen_at is not None else {"last_page_committed_at": now.isoformat()}),
    })
    if history_wait:
        budget["wait_reason"] = history_wait["state"]
        if history_wait.get("next_eligible_at"):
            budget["ready_at"] = history_wait["next_eligible_at"]
    run.status = SyncRun.Status.QUEUED
    run.finished_at = None
    if credential_wait:
        from .credential_coordination import WAIT_CODE, WAIT_MESSAGE
        run.error_code, run.masked_error_message = WAIT_CODE, WAIT_MESSAGE
    if ads_lease_wait:
        run.error_code = "ADS_LEASE_BUSY"
        run.masked_error_message = "Ads tenant lease is busy; waiting with the original frozen window."
    if video_data_wait:
        budget["wait_reason"] = "video_data_not_yet_available"
        run.error_code = "VIDEO_DATA_WAIT"
        run.masked_error_message = "Video metrics are not available yet; waiting one hour before continuing the frozen scope."
    if retry_after is not None:
        if mysql_lock_first_seen_at is not None:
            budget["wait_reason"] = "video_database_lock"
            budget["video_lock_first_seen_at"] = mysql_lock_first_seen_at
            run.error_code = "VIDEO_LOCK_WAIT"
            run.masked_error_message = "Video metrics are waiting for a MySQL lock; the current cursor will resume after cooldown."
        else:
            budget["wait_reason"] = "creator_shared_rate_limit"
            budget["creator_rate_limit_first_seen_at"] = creator_rate_first_seen_at
            run.error_code = "CREATOR_SHARED_RATE_LIMIT_WAIT"
            run.masked_error_message = "TikTok Creator search is under a shared rate limit; the current cursor will resume after cooldown."
    run.masked_log = sanitize_payload({**(run.masked_log or {}), "runtime_budget": budget})
    _save_run(run)
    sync_job.status = SyncJob.Status.IDLE
    sync_job.lock_token = ""
    sync_job.lock_expires_at = None
    sync_job.lock_heartbeat_at = now
    sync_job.save(update_fields=["status", "lock_token", "lock_expires_at", "lock_heartbeat_at", "updated_at"])
    if hasattr(run, "schedule_dispatch"):
        SyncScheduleDispatch.objects.filter(sync_run=run).update(
            status="queued", finished_at=None, reason=run.masked_error_message if credential_wait or ads_lease_wait or video_data_wait or retry_after is not None else "本段时间预算已用完，分页进度已保存，等待续跑。",
        )
def record_retry_failure(sync_job, error_message, retry_count):
    run = SyncRun.objects.create(
        tenant=sync_job.tenant,
        sync_job=sync_job,
        run_id=_run_id(),
        idempotency_key=f"{sync_job.id}:retry:{retry_count}:{uuid.uuid4().hex}",
        status=SyncRun.Status.FAILED,
        started_at=timezone.now(),
        finished_at=timezone.now(),
        retry_count=retry_count,
        error_code="MAX_RETRY_EXCEEDED" if retry_count >= sync_job.max_retry_count else "RETRYABLE_ERROR",
        masked_error_message=sanitize_text(error_message),
        failed_count=1,
    )
    return run
def record_webhook_event(tenant, platform, event_id, event_type, payload, signature_status):
    payload_text = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(payload_text.encode()).hexdigest()
    with transaction.atomic():
        event, created = WebhookEvent.objects.get_or_create(
            tenant=tenant,
            platform=platform,
            event_id=event_id,
            defaults={
                "event_type": event_type,
                "signature_status": signature_status,
                "payload_hash": payload_hash,
            },
        )
        if created:
            archive_webhook_payload(event, payload or {})
        else:
            event.processing_status = WebhookEvent.ProcessingStatus.DUPLICATE
            event.save(update_fields=["processing_status"])
    return event, created
