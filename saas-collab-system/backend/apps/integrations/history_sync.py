"""Durable one-shot Shopee history outbox, isolated from incremental watermarks."""
import hashlib
import json
import unicodedata
from copy import copy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import PermissionDenied, ValidationError

from .ads_subject import filter_sync_jobs
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.common.module_gate import is_module_enabled
from .models import HistorySyncBatch, HistorySyncSegment, HistorySyncTaskControl, IntegrationAuditLog, SyncCursor, SyncJob, SyncRun
from .history_schedule import blocking_runs, history_task_gate, history_authorizer, pause_for_permission, validate_execution_policy
from .security import sanitize_text
from .sync_services import _run_id, validate_manual_sync_job

AFFILIATE_MONTH_KEY = "tk-affiliate-month-close-vm-v1:"


def _is_reserved_month_key(key):
    # MySQL's deployed case/accent-insensitive collations must not allow a
    # manual spelling variant to occupy the reserved namespace first.
    folded = ''.join(c for c in unicodedata.normalize('NFKD', key).casefold()
        if not unicodedata.combining(c))
    return folded.startswith(AFFILIATE_MONTH_KEY)

def scoped_jobs(user, permission_codes):
    queryset = SyncJob.objects.filter(tenant_id=user.tenant_id).select_related(
        "integration_config", "store_authorization__store",
    )
    for code in permission_codes:
        queryset = filter_sync_jobs(user, queryset, code)
    return queryset


def history_execution_allowed(segment):
    user = history_authorizer(segment)
    codes = ["integrations.history.manage", "integrations.run_live_readonly"]
    if not user or not user.is_active or user.user_type != "internal" or not all(
        check_user_permission(user, code) and get_permission_data_scopes(user, code) for code in codes
    ):
        return False
    return scoped_jobs(user, codes).filter(pk=segment.sync_job_id).exists()


def _tiktok_store_zone(store):
    try:
        return ZoneInfo(store.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValidationError("TikTok 店铺时区配置无效，不能创建历史补采分段。")


def validate_tiktok_history_window(resource, first_day, last_day, yesterday):
    if first_day > last_day or last_day > yesterday:
        raise ValidationError("历史补采只能选择已完整结束的店铺日期。")


def _completed_video_history_days(job, store_id, first_day, last_day):
    """Return exact completed one-day windows for this tenant and store."""
    from apps.influencers.models import TikTokVideoSyncBatch

    windows = TikTokVideoSyncBatch.objects.filter(
        tenant_id=job.tenant_id, store_id=store_id, status="completed",
        window_start__gte=first_day, window_start__lte=last_day,
    ).values_list("window_start", "window_end")
    return {start for start, end in windows if end == start + timedelta(days=1)}


def _append_history_segment(segments, segment):
    if len(segments) >= 3100:
        raise ValidationError("单次历史补采最多生成3100个分段，请缩小日期范围或拆分店铺。")
    segments.append(segment)


def _affiliate_history_window(job):
    """Return a canonical, explicitly approved historical-only window, if any."""
    policy = (job.sync_scope or {}).get("affiliate") or {}
    window = policy.get("history_only_window")
    if window is None:
        return None
    if not isinstance(window, dict) or set(window) != {"start_date", "end_date"}:
        raise ValidationError("达人历史补采批准窗口格式无效。")
    try:
        start, end = date.fromisoformat(window["start_date"]), date.fromisoformat(window["end_date"])
        floor = date.fromisoformat(policy["historical_start"])
    except (TypeError, ValueError, KeyError):
        raise ValidationError("达人历史补采批准窗口格式无效。") from None
    if (window["start_date"] != start.isoformat() or window["end_date"] != end.isoformat()
            or start > end or (end - start).days >= 31 or end >= floor):
        raise ValidationError("达人历史补采批准窗口无效。")
    return {"start_date": start.isoformat(), "end_date": end.isoformat()}


def affiliate_history_day_groups(first_day, last_day, group_max=7, approved_window=None):
    """Partition inclusive local dates, splitting groups at approved-window edges."""
    if group_max < 1 or first_day > last_day:
        raise ValidationError("达人历史补采日期范围无效。")
    start = date.fromisoformat(approved_window["start_date"]) if approved_window else None
    end = date.fromisoformat(approved_window["end_date"]) if approved_window else None
    cursor = first_day
    while cursor <= last_day:
        boundary = min(last_day, cursor + timedelta(days=group_max - 1))
        if start and cursor < start <= boundary:
            boundary = start - timedelta(days=1)
        elif end and cursor <= end < boundary:
            boundary = end
        yield [cursor + timedelta(days=i) for i in range((boundary - cursor).days + 1)]
        cursor = boundary + timedelta(days=1)


def validate_tiktok_history_plan(adapter, candidate):
    frozen = getattr(candidate, "_history_frozen", None)
    if not isinstance(frozen, dict):
        return
    scope = getattr(adapter, "scope", {})
    resource = frozen.get("resource")
    key = "affiliate_plan" if resource == "affiliate_order" else "collection_plan"
    plan = scope.get(key) if isinstance(scope, dict) else None
    expected = frozen.get("provider_plan")
    if getattr(candidate, "_history_plan_initializing", False) and expected is None:
        return
    if not isinstance(plan, dict) or not isinstance(expected, dict) or plan != expected:
        raise ValidationError("TikTok 补采实际计划与创建时冻结的店铺日期不一致。")
    if frozen.get("store_id") != plan.get("store_id", frozen.get("store_id")) or frozen.get("timezone") != plan.get("timezone", frozen.get("timezone")):
        raise ValidationError("TikTok 补采店铺或时区与冻结计划不一致。")


def history_validation_job(job, segment):
    candidate = copy(job)
    monthly_batch = getattr(segment, 'batch', None)
    if monthly_batch and monthly_batch.idempotency_key.startswith(AFFILIATE_MONTH_KEY):
        if job.resource_type != 'affiliate_order' or job.integration_config.platform != 'tiktok':
            raise ValidationError('Monthly history only accepts TikTok affiliate orders.')
        candidate._monthly_affiliate_history = True
    if job.resource_type == "advertising_report":
        query = segment.scope.get("history_query")
        if not isinstance(query, dict):
            raise ValidationError("广告补采缺少已冻结的日期和报表范围，请核对原分段。")
        if job.ads_mapping_id:
            from .ads_sync import load_mapping, resolve_scope
            frozen = segment.scope.get("ads_scope")
            mapping = load_mapping(job)
            resolved = resolve_scope(mapping, {"query": query})
            if not isinstance(frozen, dict) or frozen != resolved:
                raise ValidationError("广告户映射或时区已变化；历史补采必须沿用创建时冻结的广告户范围。")
        candidate.sync_scope = {"query": dict(query)}
        return candidate
    if job.resource_type in {"affiliate_order", "video_metrics"}:
        frozen = segment.scope if isinstance(segment.scope, dict) else {}
        if frozen.get("_tiktok_history_policy") != "local_day_v1":
            raise ValidationError("TikTok 达人和视频补采缺少冻结的店铺日期计划。")
        store = job.store_authorization.store if job.store_authorization_id else None
        if not store or frozen.get("store_id") != store.pk or frozen.get("store_timezone") != store.timezone:
            raise ValidationError("TikTok 补采店铺或时区已变化，不能沿用当前分段。")
        if job.resource_type == "affiliate_order":
            days = frozen.get("local_dates")
            if not isinstance(days, list) or not 1 <= len(days) <= 7:
                raise ValidationError("达人补采分段须冻结 1～7 个完整店铺日期。")
            approved = _affiliate_history_window(job)
            segment_window = frozen.get("history_only_window")
            parsed_days = [date.fromisoformat(value) for value in days]
            wholly_approved = bool(approved and all(
                date.fromisoformat(approved["start_date"]) <= day <= date.fromisoformat(approved["end_date"])
                for day in parsed_days))
            if (segment_window != (approved if wholly_approved else None)
                    or (segment_window is not None and not wholly_approved)):
                raise ValidationError("达人补采批准窗口已变更或分段超出批准范围。")
            candidate.sync_scope = dict(job.sync_scope or {})
            if hasattr(candidate, "_frozen_sync_scope"):
                delattr(candidate, "_frozen_sync_scope")
            candidate.sync_scope["affiliate"] = {**dict(candidate.sync_scope.get("affiliate") or {}), "trial_days": list(days)}
            if wholly_approved:
                candidate.sync_scope["affiliate"]["historical_start"] = approved["start_date"]
            candidate._history_frozen = {"resource": job.resource_type, "local_dates": list(days), "store_id": store.pk,
                "timezone": store.timezone, "provider_plan": frozen.get("_frozen_adapter_plan"),
                **({"history_only_window": approved} if wholly_approved else {})}
        else:
            days = frozen.get("local_dates")
            if not isinstance(days, list) or len(days) != 1:
                raise ValidationError("视频补采分段必须恰好冻结一个店铺日期。")
            candidate.sync_scope = dict(job.sync_scope or {})
            if hasattr(candidate, "_frozen_sync_scope"):
                delattr(candidate, "_frozen_sync_scope")
            candidate._history_video_day = date.fromisoformat(days[0])
            candidate._history_frozen = {"resource": job.resource_type, "local_dates": list(days), "store_id": store.pk,
                "timezone": store.timezone, "provider_plan": frozen.get("_frozen_adapter_plan")}
        return candidate
    candidate.sync_scope = {"query": {
        "mode": "range", "start_at": datetime.fromtimestamp(segment.scope["time_from"], UTC).isoformat(),
        "end_at": datetime.fromtimestamp(segment.scope["time_to"], UTC).isoformat(), "time_basis": "created",
    }}
    return candidate


def shop_name(job):
    if job.ads_mapping_id:
        mapping = getattr(job, "ads_mapping", None)
        store = mapping.store if mapping else None
        return str(store.name if store else f"广告映射任务 #{job.pk}")
    store = job.store_authorization.store if job.store_authorization_id else None
    return str(store.name if store else f"订单任务 #{job.pk}")


def _audit(batch, user, jobs, action, detail=None):
    for job in jobs:
        IntegrationAuditLog.objects.create(
            tenant_id=batch.tenant_id, integration_config=job.integration_config,
            store_authorization=job.store_authorization, actor=user, result="success",
            action=f"history_sync_{action}", masked_detail={"batch_id": batch.pk, "job_id": job.pk,
                "start_date": str(batch.start_date), "end_date": str(batch.end_date), "platform_write": False, **(detail or {})},
        )


def _history_range(payload, now):
    zone = ZoneInfo("Asia/Shanghai")
    try:
        start_day, end_day = date.fromisoformat(payload["start_date"]), date.fromisoformat(payload["end_date"])
        if str(start_day) != payload["start_date"] or str(end_day) != payload["end_date"]:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise ValidationError("起止日期须为 YYYY-MM-DD。")
    if start_day > end_day or end_day > now.astimezone(zone).date() or (end_day - start_day).days > 3660:
        raise ValidationError("开始日期不能晚于结束日期，结束日期不能晚于今天，总范围最多十年。")
    retention_start = date(2025, 1, 1)
    if end_day < retention_start:
        raise ValidationError("历史查询不能早于 2025-01-01。")
    start_day = max(start_day, retention_start)
    start = int(datetime.combine(start_day, time.min, zone).timestamp())
    end = min(int(datetime.combine(end_day, time(23, 59, 59), zone).timestamp()), int(now.timestamp()))
    if start >= end:
        raise ValidationError("采集时间范围尚无可采集的完整秒数。")
    return start_day, end_day, start, end


def _range_snapshot(batch, segments, now):
    """Only untouched pending windows may be replaced; provider cursors are immutable."""
    jobs = {segment.sync_job_id: segment.sync_job for segment in segments}
    cursor_keys = set(SyncCursor.objects.filter(sync_job_id__in=jobs, cursor_key__startswith="history:")
                      .values_list("sync_job_id", "cursor_key"))
    protected, signature, invalid = [], [], False
    for segment in segments:
        runs = list(segment.runs.all())
        has_cursor = (segment.sync_job_id, f"history:{segment.pk}") in cursor_keys
        scope = segment.scope if isinstance(segment.scope, dict) else {}
        start, end = scope.get("time_from"), scope.get("time_to")
        invalid |= type(start) is not int or type(end) is not int or (type(start) is int and type(end) is int and start > end)
        if segment.status != "pending" or segment.attempt != 1 or segment.submitted_at or runs or has_cursor:
            protected.append(segment)
        signature.append([segment.pk, segment.sync_job_id, start, end, segment.status, segment.attempt,
                          str(segment.submitted_at or ""), has_cursor, sorted([run.pk, run.status] for run in runs)])
    try:
        zone = ZoneInfo("Asia/Shanghai")
        protected_start = str(datetime.fromtimestamp(min(s.scope["time_from"] for s in protected), zone).date()) if protected and not invalid else None
        protected_end = str(datetime.fromtimestamp(max(s.scope["time_to"] for s in protected), zone).date()) if protected and not invalid else None
    except (ValueError, OSError, OverflowError):
        invalid, protected_start, protected_end = True, None, None
    active = any(job.status == "running" or job.lock_expires_at and job.lock_expires_at > now for job in jobs.values())
    active |= any(run.status == "running" for segment in segments for run in segment.runs.all())
    custom_tiktok_local_day = any(
        segment.sync_job.resource_type in {"affiliate_order", "video_metrics"}
        for segment in segments
    )
    custom_refund_policy = any(
        segment.sync_job.resource_type == "refund_return"
        and isinstance(segment.scope, dict)
        and segment.scope.get("_refund_history_policy") == "page20_day1_v1"
        for segment in segments
    )
    custom_tiktok_refund_policy = any(
        segment.sync_job.resource_type == "refund_return"
        and isinstance(segment.scope, dict)
        and segment.scope.get("_tiktok_refund_history_policy") == "page20_day1_v1"
        for segment in segments
    )
    reason = (
        "批次缺少可调整的分段，请先核对运行记录。" if not segments else
        "达人/视频批次按已冻结的店铺日期执行；不能调整其日期计划。" if custom_tiktok_local_day else
        "广告批次按已冻结的日期续跑；追加日期请在当前补采结束后另建补采。" if any(job.resource_type == "advertising_report" for job in jobs.values()) else
        "退款小批次使用已冻结的20条分页和1天分段；当前不支持调整范围，请在受支持的恢复流程中处理。" if custom_refund_policy or custom_tiktok_refund_policy else
        "运行中的批次请先暂停，再调整补采范围。" if batch.status == "running" else
        "只有暂停或已结束的批次可以调整补采范围。" if batch.status not in {"paused", "completed", "failed"} else
        "仍有在途运行或执行锁，请等待当前执行结束后刷新。" if active else
        "分段时间范围异常，请先核对运行记录。" if invalid else ""
    )
    revision = hashlib.sha256(json.dumps({"dates": [str(batch.start_date), str(batch.end_date)], "status": batch.status,
        "segments": sorted(signature), "jobs": sorted([job.pk, job.status, str(job.lock_expires_at or "")] for job in jobs.values())},
        sort_keys=True).encode()).hexdigest()
    return {"allowed": not reason, "blocked_reason": reason, "protected_start_date": protected_start,
            "protected_end_date": protected_end, "revision": revision}, protected


def adjust_history_range(batch, user, payload):
    """Re-plan unused windows under the same job locks as dispatch; never enqueue."""
    codes = ["integrations.history.manage", "integrations.run_live_readonly"]
    if not user.is_active or user.user_type != "internal" or not all(
        check_user_permission(user, code) and get_permission_data_scopes(user, code) for code in codes
    ):
        raise PermissionDenied("调整补采范围须具备历史补采管理和真实只读同步权限。")
    if not is_module_enabled("api_integrations"):
        raise ValidationError("API 数据接入模块已停用，不能调整历史补采。")
    if not isinstance(payload, dict) or set(payload) != {"start_date", "end_date", "expected_revision"}:
        raise ValidationError("调整补采范围须提交起止日期和当前版本标识。")
    if not isinstance(payload["expected_revision"], str) or len(payload["expected_revision"]) != 64:
        raise ValidationError("批次版本标识无效，请刷新后重试。")
    now = timezone.now()
    start_day, end_day, start, end = _history_range(payload, now)
    with transaction.atomic():
        job_ids = list(batch.segments.values_list("sync_job_id", flat=True).distinct())
        jobs = list(scoped_jobs(user, ["integrations.history.manage", "integrations.run_live_readonly"])
                    .filter(pk__in=job_ids).select_for_update().order_by("pk"))
        if batch.tenant_id != user.tenant_id or not job_ids or len(jobs) != len(job_ids):
            raise PermissionDenied("只能操作全部店铺均在授权范围内的批次。")
        batch = HistorySyncBatch.objects.select_for_update().get(pk=batch.pk, tenant_id=user.tenant_id)
        segments = list(batch.segments.select_for_update().select_related("sync_job").prefetch_related("runs").order_by("pk"))
        snapshot, protected = _range_snapshot(batch, segments, now)
        if not snapshot["allowed"]:
            raise ValidationError(snapshot["blocked_reason"])
        if snapshot["revision"] != payload["expected_revision"]:
            raise ValidationError("补采范围或分段状态已变化，请刷新批次后重新调整。")
        # Preserve the original creation hash: retrying the original creation
        # request must still return this batch, not create or rewind a second one.
        if (start_day, end_day) == (batch.start_date, batch.end_date):
            return batch
        if HistorySyncSegment.objects.filter(sync_job_id__in=job_ids, batch__status__in=["running", "paused"]).exclude(batch=batch).exists():
            raise ValidationError("所选店铺已有其他未结束的历史补采批次，请先处理该批次。")
        if any(segment.scope["time_from"] < start or segment.scope["time_to"] > end for segment in protected):
            raise ValidationError(f"新范围须包含已提交或带断点的分段：{snapshot['protected_start_date']} 至 {snapshot['protected_end_date']}；不能裁掉既有采集进度。")
        preserved_ids = {segment.pk for segment in protected}
        unused_ids = [segment.pk for segment in segments if segment.pk not in preserved_ids]
        planned = []
        for job in jobs:
            sequence = max(s.sequence for s in segments if s.sync_job_id == job.pk) + 1
            covered = sorted((s.scope["time_from"], s.scope["time_to"]) for s in protected if s.sync_job_id == job.pk)
            cursor = start
            gaps = []
            for left, right in covered:
                if cursor < left:
                    gaps.append((cursor, left - 1))
                cursor = max(cursor, right + 1)
            if cursor <= end:
                gaps.append((cursor, end))
            for left, right in gaps:
                cursor = left
                tiktok = job.integration_config.platform == "tiktok"
                segment_days, page_size = (7, 50) if tiktok else (15, 100)
                while cursor <= right:
                    stop = min(cursor + segment_days * 86400 - 1, right)
                    planned.append(HistorySyncSegment(batch=batch, sync_job=job, sequence=sequence,
                        scope={"time_from": cursor, "time_to": stop, "time_basis": "created", "page_size": page_size}))
                    cursor, sequence = stop + 1, sequence + 1
        # PROTECT on SyncRun.history_segment is a final safety net; runs and
        # history/default cursors/checkpoints and ingested rows are never deleted.
        batch.segments.filter(pk__in=unused_ids).delete()
        HistorySyncSegment.objects.bulk_create(planned)
        old_dates = {"start_date": str(batch.start_date), "end_date": str(batch.end_date)}
        batch.start_date, batch.end_date, batch.status, batch.finished_at = start_day, end_day, "paused", None
        batch.save(update_fields=["start_date", "end_date", "status", "finished_at"])
        _audit(batch, user, jobs, "adjust_range", {"old_range": old_dates,
            "new_range": {"start_date": str(start_day), "end_date": str(end_day)},
            "preserved_segments": len(protected), "replaced_pending_segments": len(unused_ids),
            "new_pending_segments": len(planned), "previous_revision": snapshot["revision"], "auto_resumed": False})
        return batch


def create_history_batch(user, payload, *, affiliate_month=False):
    if not is_module_enabled("api_integrations"):
        raise ValidationError("API 数据接入模块已停用，不能创建历史补采。")
    if not isinstance(payload, dict) or set(payload) - {"name", "job_ids", "start_date", "end_date", "idempotency_key", "execution_policy", "advertising_datasets", "refund_page_size", "refund_segment_days"}:
        raise ValidationError("历史补采参数无效。")
    refund_policy_requested = "refund_page_size" in payload or "refund_segment_days" in payload
    if refund_policy_requested and not {"refund_page_size", "refund_segment_days"}.issubset(payload):
        raise ValidationError("退款小批次参数须同时提交退款分页数和分段天数。")
    if refund_policy_requested and (
        type(payload["refund_page_size"]) is not int or payload["refund_page_size"] != 20
        or type(payload["refund_segment_days"]) is not int or payload["refund_segment_days"] != 1
    ):
        raise ValidationError("当前仅支持退款小批次预设：refund_page_size=20、refund_segment_days=1。")
    ids = payload.get("job_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(type(pk) is not int or pk < 1 for pk in ids):
        raise ValidationError("请选择 1～100 个店铺订单任务。")
    ids = sorted(set(ids))
    key = str(payload.get("idempotency_key") or "").strip()
    name = str(payload.get("name") or "Shopee 历史补采").strip()
    if not key or len(key) > 100 or not name or len(name) > 120:
        raise ValidationError("批次名称或幂等键无效。")
    if _is_reserved_month_key(key) != bool(affiliate_month):
        raise ValidationError('Invalid reserved monthly affiliate batch key.')
    now = timezone.now()
    start_day, end_day, start, end = _history_range(payload, now)
    if affiliate_month and (start_day.day != 1 or (end_day + timedelta(days=1)).day != 1
            or start_day.year != end_day.year or start_day.month != end_day.month
            or key != AFFILIATE_MONTH_KEY + start_day.strftime('%Y-%m')):
        raise ValidationError('Monthly history must cover one exact completed calendar month.')
    normalized = {"job_ids": ids, "start_date": str(start_day), "end_date": str(end_day), "name": name}
    policy = validate_execution_policy(payload.get("execution_policy", {}))
    if "execution_policy" in payload:
        normalized["execution_policy"] = policy
    if "advertising_datasets" in payload:
        datasets = payload["advertising_datasets"]
        if not isinstance(datasets, list) or not datasets or any(not isinstance(value, str) for value in datasets):
            raise ValidationError("广告报表类型无效。")
        normalized["advertising_datasets"] = sorted(set(datasets))
    if refund_policy_requested:
        normalized["refund_page_size"] = payload["refund_page_size"]
        normalized["refund_segment_days"] = payload["refund_segment_days"]
    fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()
    with transaction.atomic():
        jobs = list(scoped_jobs(user, ["integrations.history.manage", "integrations.run_live_readonly"])
                    .filter(pk__in=ids).select_for_update().order_by("pk"))
        if len(jobs) != len(ids):
            raise PermissionDenied("所选任务超出权限范围或不存在。")
        if affiliate_month:
            for job in jobs:
                approved = _affiliate_history_window(job)
                if (job.integration_config.platform != 'tiktok' or job.resource_type != 'affiliate_order'
                        or not job.is_enabled or job.status == 'disabled' or not approved
                        or approved['start_date'] > start_day.isoformat() or approved['end_date'] < end_day.isoformat()):
                    raise ValidationError('Monthly history requires enabled TikTok affiliate jobs and an explicit approved full-month window.')
        if "advertising_datasets" in payload and any(job.resource_type != "advertising_report" for job in jobs):
            raise ValidationError("广告报表参数只能用于广告任务。")
        if refund_policy_requested and any(job.resource_type != "refund_return" for job in jobs):
            raise ValidationError("退款小批次参数只能用于退款任务，不能与其他资源类型混合。")
        if refund_policy_requested and (end_day - start_day).days * len(jobs) + len(jobs) > 3100:
            raise ValidationError("退款小批次单次最多生成3100个分段，请缩小日期范围或拆分店铺。")
        existing = HistorySyncBatch.objects.filter(tenant_id=user.tenant_id, idempotency_key=key).first()
        if existing:
            if existing.request_hash != fingerprint:
                raise ValidationError("幂等键已经用于不同的历史补采请求。")
            return existing
        # Locking the common job serializes overlapping batch creation on MySQL.
        # Completed work for a selected job must not be blocked by unfinished
        # work for other jobs in the shared batch.
        active_segments = HistorySyncSegment.objects.filter(
            sync_job_id__in=ids, batch__status__in=["running", "paused"],
        ).exclude(status__in=["success", "superseded"])
        active_history_runs = SyncRun.objects.filter(
            sync_job_id__in=ids, history_segment__isnull=False,
            history_segment__batch__status__in=["running", "paused"],
            status__in=[SyncRun.Status.QUEUED, SyncRun.Status.RUNNING],
        )
        if active_segments.exists() or active_history_runs.exists():
            raise ValidationError("所选店铺已有未结束的历史补采批次，请先继续或处理该批次。")
        batch = HistorySyncBatch.objects.create(tenant_id=user.tenant_id, created_by=user, name=name,
            idempotency_key=key, request_hash=fingerprint, start_date=start_day, end_date=end_day)
        segments = []
        for job in jobs:
            platform = job.integration_config.platform
            shopee_resource = platform == "shopee" and job.resource_type in {"sales_order", "refund_return", "settlement_bill", "advertising_report"}
            tiktok_resource = platform == "tiktok" and job.resource_type in {"sales_order", "refund_return", "settlement_bill", "affiliate_order", "video_metrics"}
            tiktok_ads = platform == "tiktok" and job.resource_type == "advertising_report" and bool(job.ads_mapping_id)
            authorized_shop_job = bool(job.store_authorization_id) and not job.ads_mapping_id
            if not (shopee_resource and authorized_shop_job or tiktok_resource and authorized_shop_job or tiktok_ads and not job.store_authorization_id):
                raise ValidationError("仅支持已授权 Shopee 店铺的销售、退款、结算和广告任务、已授权 TikTok 店铺的销售、退款、结算任务，以及映射授权的 TikTok BASIC 广告任务。")
            if not job.is_enabled or job.status == "disabled":
                raise ValidationError(f"{shop_name(job)}：请先启用同步任务。")
            if job.resource_type == "advertising_report":
                if platform == "tiktok":
                    if "advertising_datasets" in payload:
                        raise ValidationError("TikTok Ads 历史补采固定为 BASIC/AUCTION_CAMPAIGN spend 报表，不接受 Shopee 报表类型。")
                    from .history_tiktok_ads import tiktok_ads_history_scopes
                    scopes = tiktok_ads_history_scopes(job, payload, now)
                else:
                    from .history_advertising import advertising_history_scopes
                    scopes = advertising_history_scopes(job, payload, now)
                for sequence, scope in enumerate(scopes, 1):
                    segment = HistorySyncSegment(batch=batch, sync_job=job, sequence=sequence, scope=scope)
                    validate_manual_sync_job(history_validation_job(job, segment), live_only=True)
                    _append_history_segment(segments, segment)
                continue
            if platform == "tiktok" and job.resource_type in {"affiliate_order", "video_metrics"}:
                if refund_policy_requested or "advertising_datasets" in payload:
                    raise ValidationError("达人/视频补采不接受其他资源的分段参数。")
                store = job.store_authorization.store
                zone = _tiktok_store_zone(store)
                # Request dates are calendar dates; interpret them in each
                # selected store's timezone instead of converting Shanghai UTC bounds.
                first_day, last_day = start_day, end_day
                yesterday = now.astimezone(zone).date() - timedelta(days=1)
                validate_tiktok_history_window(job.resource_type, first_day, last_day, yesterday)
                group_size = 7 if job.resource_type == "affiliate_order" else 1
                approved_window = _affiliate_history_window(job) if job.resource_type == "affiliate_order" else None
                completed_video_days = (
                    _completed_video_history_days(job, store.pk, first_day, last_day)
                    if job.resource_type == "video_metrics" else set()
                )
                cursor_day, sequence = first_day, 1
                affiliate_groups = (iter(affiliate_history_day_groups(first_day, last_day, group_size, approved_window))
                                    if job.resource_type == "affiliate_order" else None)
                while cursor_day <= last_day:
                    if job.resource_type == "video_metrics" and cursor_day in completed_video_days:
                        cursor_day += timedelta(days=1)
                        continue
                    segment_days = (next(affiliate_groups) if affiliate_groups is not None else
                                    [cursor_day])
                    local_start = datetime.combine(segment_days[0], time.min, zone).astimezone(UTC)
                    local_end = datetime.combine(segment_days[-1] + timedelta(days=1), time.min, zone).astimezone(UTC) - timedelta(seconds=1)
                    scope = {"time_from": int(local_start.timestamp()), "time_to": int(local_end.timestamp()),
                        "time_basis": "store_local_day", "page_size": 50,
                        "_tiktok_history_policy": "local_day_v1", "store_id": store.pk,
                        "store_timezone": store.timezone, "local_dates": [d.isoformat() for d in segment_days]}
                    if job.resource_type == "affiliate_order" and approved_window and all(
                        date.fromisoformat(approved_window["start_date"]) <= d <= date.fromisoformat(approved_window["end_date"])
                        for d in segment_days):
                        scope["history_only_window"] = approved_window
                    segment = HistorySyncSegment(batch=batch, sync_job=job, sequence=sequence, scope=scope)
                    candidate = history_validation_job(job, segment)
                    candidate._history_plan_initializing = True
                    validated_adapter = validate_manual_sync_job(candidate, live_only=True)
                    frozen = getattr(candidate, "_history_frozen", None)
                    if validated_adapter is None:
                        raise ValidationError("TikTok 历史补采适配器未返回已验证的冻结计划。")
                    if job.resource_type == "affiliate_order":
                        actual = getattr(validated_adapter, "scope", {}).get("affiliate_plan")
                        if not isinstance(actual, dict) or actual.get("store_id") != store.pk or actual.get("timezone") != store.timezone or actual.get("days") != scope["local_dates"]:
                            raise ValidationError("达人适配器计划与冻结的店铺日期不一致。")
                        scope["_frozen_adapter_plan"] = actual
                    else:
                        actual = getattr(validated_adapter, "scope", {}).get("collection_plan")
                        if not isinstance(actual, dict) or actual.get("units") != scope["local_dates"] or actual.get("resource") != "video_metrics":
                            raise ValidationError("视频适配器计划与冻结的单日范围不一致。")
                        scope["_frozen_adapter_plan"] = actual
                    segment.scope = scope
                    _append_history_segment(segments, segment)
                    sequence += 1
                    cursor_day = segment_days[-1] + timedelta(days=1)
                continue
            cursor, sequence = start, 1
            if refund_policy_requested:
                segment_days, page_size = 1, 20
            elif platform == "tiktok":
                segment_days, page_size = 7, 50
            else:
                segment_days, page_size = 15, 100
            while cursor <= end:
                stop = min(cursor + segment_days * 86400 - 1, end)
                segment = HistorySyncSegment(batch=batch, sync_job=job, sequence=sequence,
                    scope={"time_from": cursor, "time_to": stop, "time_basis": "created", "page_size": page_size,
                           **({"_refund_history_policy": "page20_day1_v1"} if refund_policy_requested and platform == "shopee" else {}),
                           **({"_tiktok_refund_history_policy": "page20_day1_v1"} if refund_policy_requested and platform == "tiktok" else {})})
                if sequence == 1:
                    validate_manual_sync_job(history_validation_job(job, segment), live_only=True)
                _append_history_segment(segments, segment)
                cursor, sequence = stop + 1, sequence + 1
        if not segments:
            raise ValidationError("所选范围已经补采完成，没有待补采分段。")
        HistorySyncSegment.objects.bulk_create(segments)
        HistorySyncTaskControl.objects.bulk_create([
            HistorySyncTaskControl(batch=batch, sync_job=job, execution_policy=policy,
                                   authorized_by=user, authority_assigned=True) for job in jobs
        ])
        _audit(batch, user, jobs, "create", {"execution_policy": policy, "advertising_datasets": normalized.get("advertising_datasets", []),
            **({"refund_page_size": 20, "refund_segment_days": 1} if refund_policy_requested else {})})
        return batch


def update_batch_status(batch_id):
    batch = HistorySyncBatch.objects.select_for_update().get(pk=batch_id)
    if batch.status == "paused":
        return
    if not batch.segments.exclude(status__in=["success", "failed", "superseded"]).exists():
        batch.status = "failed" if batch.segments.filter(status="failed").exists() else "completed"
        batch.finished_at = timezone.now()
        batch.save(update_fields=["status", "finished_at"])


def batch_action(batch, user, action, payload=None):
    if action == "adjust_range":
        return adjust_history_range(batch, user, payload)
    if payload:
        raise ValidationError("此操作不接受额外参数。")
    if action not in {"pause", "resume", "retry_failed"}:
        raise ValidationError("不支持的历史补采操作。")
    with transaction.atomic():
        audit_detail = {}
        job_ids = list(batch.segments.values_list("sync_job_id", flat=True).distinct())
        jobs = list(scoped_jobs(user, ["integrations.history.manage", "integrations.run_live_readonly"])
                    .filter(pk__in=job_ids).select_for_update().order_by("pk"))
        if len(jobs) != len(job_ids):
            raise PermissionDenied("只能操作全部店铺均在授权范围内的批次。")
        batch = HistorySyncBatch.objects.select_for_update().get(pk=batch.pk)
        if action == "pause":
            if batch.status == "running":
                batch.status = "paused"
        elif action == "resume":
            if batch.status != "paused":
                raise ValidationError("只有暂停的批次可以继续。")
            batch.status = "running"
        else:
            failed = list(batch.segments.select_for_update().filter(status="failed").order_by("sync_job_id", "sequence"))
            if not failed:
                raise ValidationError("没有失败分段需要重试。")
            job_map = {job.pk: job for job in jobs}
            retryable = []
            for segment in failed:
                job = job_map[segment.sync_job_id]
                if not job.is_enabled or job.status == "disabled":
                    continue
                try:
                    validate_manual_sync_job(history_validation_job(job, segment), live_only=True)
                except ValidationError:
                    # Leave unresolved authorization/configuration failures and
                    # jobs currently running untouched; other shops may recover.
                    continue
                retryable.append(segment)
            if not retryable:
                raise ValidationError("当前没有可恢复的失败分段；请先处理授权、配置或在途运行，再重试。")
            for segment in retryable:
                segment.status, segment.attempt, segment.submitted_at = "pending", segment.attempt + 1, None
                segment.save(update_fields=["status", "attempt", "submitted_at"])
            # Requeueing failed segments is not permission to resume a paused
            # batch. Only the explicit resume action may reopen dispatch.
            if batch.status != "paused":
                batch.status = "running"
            audit_detail = {"retried_segments": len(retryable), "skipped_segments": len(failed) - len(retryable),
                            "batch_status": batch.status, "kept_paused": batch.status == "paused"}
        batch.finished_at = None
        batch.save(update_fields=["status", "finished_at"])
        update_batch_status(batch.pk)
        _audit(batch, user, jobs, action, audit_detail)
    batch.refresh_from_db()
    return batch


def reconcile_terminal_history_batches(limit=20):
    """Repair a missed batch aggregate without dispatching or retrying work."""
    from django.db.models import Exists, OuterRef
    unfinished = HistorySyncSegment.objects.filter(batch_id=OuterRef("pk")).exclude(
        status__in=["success", "failed", "superseded"])
    candidate_ids = list(HistorySyncBatch.objects.filter(status="running")
        .annotate(has_unfinished=Exists(unfinished)).filter(has_unfinished=False)
        .order_by("pk").values_list("pk", flat=True)[:max(1, min(limit, 100))])
    for batch_id in candidate_ids:
        with transaction.atomic():
            batch = HistorySyncBatch.objects.select_for_update().get(pk=batch_id)
            # Recheck after locking: pause/range adjustment can race selection.
            if batch.status == "running":
                update_batch_status(batch.pk)


def dispatch_history_segments(enqueue, now=None, limit=20, delivery_snapshot=None, admission=None):
    """Retry broker delivery with the same run/sequence, never repeat a completed segment."""
    now = now or timezone.now()
    if not is_module_enabled("api_integrations"):
        return 0
    submitted = 0
    from .sync_delivery import observe_delivery, read_delivery_snapshot
    delivery_snapshot = delivery_snapshot if delivery_snapshot is not None else read_delivery_snapshot()
    from .sync_dispatch_policy import fair_job_ids, mark_served
    reconcile_terminal_history_batches(limit)
    pending = HistorySyncSegment.objects.filter(batch__status="running").exclude(status__in=["success", "failed", "superseded"])
    job_ids = fair_job_ids(SyncJob.objects.filter(pk__in=pending.values("sync_job_id")), "history", limit)
    for job_id in job_ids:
        if submitted >= limit:
            break
        with transaction.atomic():
            job = SyncJob.objects.select_for_update().get(pk=job_id)
            segments = HistorySyncSegment.objects.filter(sync_job=job, batch__status="running").order_by("batch_id", "sequence")
            # Reconcile terminal runs after worker loss or a committed run followed by process death.
            for segment in segments.filter(status__in=["queued", "running"]).select_for_update():
                run = segment.runs.order_by("-id").first()
                if run and run.status in {"success", "failed", "cancelled"}:
                    segment.status = "success" if run.status == "success" else "failed"
                    segment.save(update_fields=["status"])
                    update_batch_status(segment.batch_id)
            active_runs = list(blocking_runs(job.runs.filter(status__in=["queued", "running"])
                .exclude(history_segment__batch__status="paused"), now).order_by("pk")[:2])
            if active_runs:
                # A yielded later segment owns this job's continuation. Picking
                # an earlier retry first would then block both on the same run.
                # Ambiguous or non-history executions must still fail closed.
                if len(active_runs) != 1 or active_runs[0].status != "queued":
                    continue
                active_run = active_runs[0]
                segment = segments.exclude(status__in=["success", "failed", "superseded"]).filter(
                    pk=active_run.history_segment_id).select_for_update().first()
                if not segment or active_run.idempotency_key != f"history:{segment.pk}:{segment.attempt}":
                    continue
            else:
                # An older restored batch can be paused or outside its window
                # while another batch for this job is runnable. Preserve the
                # ordering within each eligible batch, not a blocked batch's
                # implicit ownership of the entire job.
                segment, gates = None, {}
                for candidate in segments.exclude(status__in=["success", "failed", "superseded"]).select_related("batch").select_for_update():
                    if candidate.batch_id not in gates:
                        gates[candidate.batch_id] = history_task_gate(candidate.batch, job.pk, now)["allowed"]
                    if gates[candidate.batch_id]:
                        segment = candidate
                        break
            if not segment or not job.is_enabled or job.status in {"running", "disabled"} or (job.lock_expires_at and job.lock_expires_at > now):
                continue
            if not history_task_gate(segment.batch, job.pk, now)["allowed"]:
                continue
            if not history_execution_allowed(segment):
                pause_for_permission(segment)
                continue
            from .scheduler import paused_until
            pause = paused_until(job)
            if pause and pause > now:
                continue
            if blocking_runs(job.runs.filter(status__in=["queued", "running"]).exclude(history_segment=segment)
                .exclude(history_segment__batch__status="paused"), now).exists():
                continue
            run = segment.runs.filter(idempotency_key=f"history:{segment.pk}:{segment.attempt}").first()
            if run and run.status != "queued":
                continue
            budget = (run.masked_log or {}).get("runtime_budget", {}) if run else {}
            ready = parse_datetime(str(budget.get("ready_at") or ""))
            if ready and ready > now:
                continue
            if segment.submitted_at and segment.submitted_at > now - timedelta(seconds=180):
                continue
            new_run = run is None
            if new_run and admission is not None and not admission.claim(job, "history"):
                continue
            if run is None:
                run = SyncRun.objects.create(tenant_id=job.tenant_id, sync_job=job, history_segment=segment,
                    run_id=_run_id(), idempotency_key=f"history:{segment.pk}:{segment.attempt}", status="queued",
                    enqueued_at=now, masked_log={"execution_mode": "live_readonly", "trigger_type": "history",
                        "history_batch_id": segment.batch_id, "history_segment_id": segment.pk})
            sequence = int(budget.get("sequence", 0))
            state = observe_delivery(run, delivery_snapshot, sequence, now)
            if state == "present" or (segment.submitted_at and state == "unknown"):
                continue
            if not new_run and admission is not None and not admission.claim(job, "history"):
                continue
            segment.status, segment.submitted_at = "queued", now
            segment.save(update_fields=["status", "submitted_at"])
            key = run.idempotency_key
        try:
            mark_served(job, "history", now)
            enqueue(job_id, key, sequence)
            submitted += 1
        except Exception:
            # Uncertain broker outcome: do not reset the durable key or generate a second run.
            pass
    return submitted


def batch_data(batch, visible_job_ids, manageable_job_ids=None):
    from .automatic_refresh import credential_refresh_state
    segments = list(batch.segments.filter(sync_job_id__in=visible_job_ids)
        .select_related("sync_job__store_authorization__store", "sync_job__ads_mapping__store").prefetch_related("runs"))
    shops = {}
    for segment in segments:
        item = shops.setdefault(segment.sync_job_id, {"job_id": segment.sync_job_id, "shop_name": shop_name(segment.sync_job),
            "resource_type": segment.sync_job.resource_type,
            "status": batch.status, "total_segments": 0, "success_segments": 0, "failed_segments": 0, "superseded_segments": 0,
            "fetched_count": 0, "last_error": "", "waiting_for_refresh": 0})
        if "authorization" not in item:
            item["authorization"] = (credential_refresh_state(segment.sync_job.store_authorization)
                if segment.sync_job.store_authorization_id else {"state": "not_applicable", "expired": False,
                    "requires_manual_recovery": False, "expires_at": None})
        item["total_segments"] += segment.status != "superseded"
        item["success_segments"] += segment.status == "success"
        item["failed_segments"] += segment.status == "failed"
        item["superseded_segments"] += segment.status == "superseded"
        runs = list(segment.runs.all())
        item["fetched_count"] += sum(run.fetched_count for run in runs)
        if runs:
            latest = max(runs, key=lambda run: run.pk)
            item["waiting_for_refresh"] += (latest.status == "queued" and latest.error_code == "WAITING_CREDENTIAL_REFRESH"
                                            and item["authorization"]["state"] in {"due", "refreshing", "retry_wait"})
            if segment.status != "superseded" and latest.status in {"failed", "cancelled"} and latest.masked_error_message:
                text = sanitize_text(latest.masked_error_message)
                item["last_error"] = (
                    "该分段执行时授权已过期；请查看下方当前授权状态。" if "主体授权已过期" in text else
                    "数据库死锁，重试已耗尽；待锁冲突处理后重试失败分段。" if "1213" in text or "死锁" in text else
                    "数据库锁等待超时；待锁冲突处理后重试失败分段。" if "1205" in text or "锁等待超时" in text else text
                )
    for item in shops.values():
        authorization = item["authorization"]
        item["recovery_hint"] = (
            "当前授权需人工处理，请先恢复授权并做只读检查。" if authorization["requires_manual_recovery"] or authorization["expired"] and authorization["state"] == "disabled" else
            "正在等待自动续期，采集断点已保留。" if item["waiting_for_refresh"] else
            "当前授权尚未到期；历史失败不会自动消失，可重试可恢复失败分段。" if item["failed_segments"] else
            "自动续期开关不代表采集成功，请结合最近实际续期和分段结果。"
        )
        if item["failed_segments"]:
            item["status"] = "failed"
        elif item["success_segments"] == item["total_segments"]:
            item["status"] = "completed"
        gate = history_task_gate(batch, item["job_id"])
        item["execution_policy"] = gate["policy"]
        item["next_eligible_at"] = gate["next_eligible_at"]
        item["pause_reason"] = gate.get("pause_reason", "")
        item["execution_state"] = item["status"] if item["status"] in {"completed", "failed"} else gate["state"]
        if item["status"] != "completed" and gate["state"] in {"paused", "waiting_window", "invalid_schedule"}:
            item["execution_state"] = gate["state"]
    result = {"id": batch.pk, "name": batch.name, "status": batch.status, "start_date": str(batch.start_date),
        "end_date": str(batch.end_date), "created_at": batch.created_at.isoformat(), "shops": list(shops.values())}
    adjustment, _ = _range_snapshot(batch, segments, timezone.now())
    if batch.segments.exclude(sync_job_id__in=manageable_job_ids or []).exists() or batch.segments.exclude(sync_job_id__in=visible_job_ids).exists():
        adjustment.update(allowed=False, blocked_reason="需要全部店铺的数据范围及历史补采管理、真实只读同步权限。")
    elif not is_module_enabled("api_integrations"):
        adjustment.update(allowed=False, blocked_reason="API 数据接入模块已停用。")
    elif HistorySyncSegment.objects.filter(sync_job_id__in=[s.sync_job_id for s in segments],
            batch__status__in=["running", "paused"]).exclude(batch=batch).exists():
        adjustment.update(allowed=False, blocked_reason="所选店铺已有其他未结束的历史补采批次，请先处理该批次。")
    result["range_adjustment"] = adjustment
    if batch.idempotency_key.startswith(AFFILIATE_MONTH_KEY):
        adjustment.update(allowed=False, blocked_reason='联盟月结批次的完整月份与冻结分段不可调整。')
        cohort = set(batch.task_controls.values_list('sync_job_id', flat=True))
        if cohort and cohort.issubset(set(visible_job_ids)):
            from apps.influencers.monthly_affiliate import month_close_stage
            result['month_close_stage'] = month_close_stage(batch)
    for field in ["total_segments", "success_segments", "failed_segments", "superseded_segments", "fetched_count"]:
        result[field] = sum(item[field] for item in shops.values())
    return result
