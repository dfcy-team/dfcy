from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission
from rest_framework.exceptions import PermissionDenied, ValidationError
from apps.common.responses import success_response
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from .history_sync import batch_action, batch_data, create_history_batch, scoped_jobs, shop_name
from .models import HistorySyncBatch


class HistoryBatchPermission(BasePermission):
    read_permission_code = "integrations.history.view"
    write_permission_code = "integrations.history.manage"
    permission_codes = ("integrations.run_live_readonly",)
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated and user.is_active and user.user_type == "internal"):
            return False
        codes = ["integrations.history.view"] if request.method == "GET" else [
            "integrations.history.manage", "integrations.run_live_readonly",
        ]
        return all(check_user_permission(user, code) and get_permission_data_scopes(user, code) for code in codes)


def manageable_ids(user):
    codes = ["integrations.history.manage", "integrations.run_live_readonly"]
    if not all(check_user_permission(user, code) and get_permission_data_scopes(user, code) for code in codes):
        return []
    return list(scoped_jobs(user, codes).values_list("pk", flat=True))


@api_view(["GET", "POST"])
@permission_classes([HistoryBatchPermission])
def collection(request):
    code = "integrations.history.view" if request.method == "GET" else "integrations.history.manage"
    jobs = scoped_jobs(request.user, [code])
    if request.method == "GET" and request.query_params.get("sync_job_id") is not None:
        selected = request.query_params.get("sync_job_id", "")
        if not selected.isascii() or not selected.isdecimal() or int(selected) < 1:
            raise ValidationError("同步任务 ID 必须为正整数。")
        jobs = jobs.filter(pk=int(selected))
    if request.method == "GET" and request.query_params.get("view") == "warehouse_history":
        if request.query_params.get("sync_job_id") is None:
            raise ValidationError("必须指定同步任务。")
        job = jobs.first()
        if job is None:
            raise PermissionDenied("任务不存在或超出权限范围。")
        return success_response(warehouse_history_data(job, request.user))
    ids = list(jobs.values_list("pk", flat=True))
    editable_ids = manageable_ids(request.user)
    if request.method == "POST":
        batch = create_history_batch(request.user, request.data)
        return success_response(batch_data(batch, ids, editable_ids))
    if request.query_params.get("batch_id") is not None:
        from .history_recovery import task_diagnostics
        raw_batch, raw_page = request.query_params.get("batch_id", ""), request.query_params.get("segment_page", "1")
        if request.query_params.get("sync_job_id") is None or len(ids) != 1:
            raise PermissionDenied("诊断须指定有查看权限的单个同步任务。")
        if any(not value.isascii() or not value.isdecimal() or int(value) < 1 for value in (raw_batch, raw_page)) or int(raw_page) > 10000:
            raise ValidationError("补采批次或诊断页码无效。")
        batch = HistorySyncBatch.objects.filter(pk=int(raw_batch), tenant=request.user.tenant, segments__sync_job_id=ids[0]).first()
        if not batch:
            raise PermissionDenied("补采批次不存在或超出当前任务范围。")
        return success_response(task_diagnostics(batch, jobs.get(pk=ids[0]), page=int(raw_page), can_manage=ids[0] in editable_ids))
    batches = HistorySyncBatch.objects.filter(tenant_id=request.user.tenant_id,
        segments__sync_job_id__in=ids).distinct().order_by("-id")[:50]
    from django.db.models import Q
    eligible = jobs.filter(
        Q(integration_config__platform="shopee", resource_type__in=["sales_order", "refund_return", "settlement_bill", "advertising_report"], store_authorization__isnull=False)
        | Q(integration_config__platform="tiktok", resource_type__in=["sales_order", "refund_return", "settlement_bill", "affiliate_order", "video_metrics"], store_authorization__isnull=False)
        | Q(integration_config__platform="tiktok", resource_type="advertising_report", ads_mapping__isnull=False),
    )
    options = []
    for job in eligible[:300]:
        reason = ""
        if not job.is_enabled or job.status == "disabled":
            reason = "请先启用同步任务"
        # Preflight only reads configuration; never requests provider data/token.
        elif job.integration_config.environment not in {"pilot", "production"}:
            reason = "仅支持试运行或生产配置"
        options.append({"id": job.pk, "shop_name": shop_name(job), "resource_type": job.resource_type,
            "platform": job.integration_config.platform, "ads_mapping_id": job.ads_mapping_id,
            "advertiser_timezone": job.ads_mapping.timezone if job.ads_mapping_id else "",
            "is_enabled": job.is_enabled, "blocked_reason": reason})
    records = []
    for batch in batches:
        record = batch_data(batch, ids, editable_ids)
        # A legacy batch may span other jobs even when its visible shops are
        # filtered. Task-local controls must never silently operate those jobs.
        record["task_action_allowed"] = (
            not batch.segments.exclude(sync_job_id__in=ids).exists()
            and not batch.segments.exclude(sync_job_id__in=editable_ids).exists()
        )
        # Keep the old flag's whole-batch meaning for older frontends. New clients
        # must include sync_job_id and a revision to use the scoped action API.
        if request.query_params.get("sync_job_id") is not None and len(ids) == 1:
            from .history_recovery import task_revision
            from .history_schedule import history_task_gate
            selected_job = jobs.get(pk=ids[0])
            record["task_control"] = {"sync_job_id": ids[0], "can_manage": ids[0] in editable_ids,
                                      "revision": task_revision(batch, selected_job),
                                      "execution": history_task_gate(batch, ids[0])}
        records.append(record)
    return success_response({"batches": records, "jobs": options,
                             "features": ["advertising_backfill", "tiktok_backfill", "tiktok_affiliate_backfill",
                                          "tiktok_video_metrics_backfill", "task_controls", "night_windows", "segment_recovery"]})


@api_view(["POST"])
@permission_classes([HistoryBatchPermission])
def action(request, pk):
    if not isinstance(request.data, dict):
        raise ValidationError("历史补采操作参数无效。")
    if "sync_job_id" in request.data:
        from .history_recovery import task_action, task_diagnostics
        batch = HistorySyncBatch.objects.filter(pk=pk, tenant=request.user.tenant).first()
        if not batch:
            raise PermissionDenied("批次不存在或超出当前租户。")
        batch, result = task_action(batch, request.user, request.data)
        job = scoped_jobs(request.user, ["integrations.history.manage", "integrations.run_live_readonly"]).get(pk=request.data["sync_job_id"])
        return success_response({"result": result, "diagnostics": task_diagnostics(batch, job, can_manage=True)})
    fields = {"action", "start_date", "end_date", "expected_revision"} if request.data.get("action") == "adjust_range" else {"action"}
    if set(request.data) != fields:
        raise ValidationError("历史补采操作参数无效。")
    batch = HistorySyncBatch.objects.filter(pk=pk, tenant_id=request.user.tenant_id).first()
    if not batch:
        raise PermissionDenied("批次不存在或超出当前租户。")
    payload = {key: value for key, value in request.data.items() if key != "action"}
    batch = batch_action(batch, request.user, request.data["action"], payload)
    ids = list(scoped_jobs(request.user, ["integrations.history.manage"]).values_list("pk", flat=True))
    return success_response(batch_data(batch, ids, manageable_ids(request.user)))


def warehouse_history_data(job, user=None):
    """Read-only frozen-window summary; discovery exhaustion is not coverage."""
    from .models import SyncCursor, SyncRun
    if job.resource_type != "warehouse_order_history_lookup":
        raise ValidationError("仅支持历史出库任务。")
    scope = job.sync_scope or {}
    window = scope.get("warehouse_window") or {}
    dates = {"history_november_2026": ("2026-11-01", "2026-11-30"),
             "history_september_2026": ("2026-09-01", "2026-09-30")}
    if window.get("mode") not in dates:
        raise ValidationError("不支持的历史出库冻结窗口。")
    start, end = dates[window["mode"]]
    schedule = scope.get("schedule") or {}
    cursor = SyncCursor.objects.filter(tenant_id=job.tenant_id, sync_job_id=job.pk,
                                       cursor_key="warehouse-discovery").first()
    state = (cursor.detail_state or {}) if cursor else {}
    runs = SyncRun.objects.filter(tenant_id=job.tenant_id, sync_job_id=job.pk).order_by("-id")[:20]
    return {"kind": "warehouse_history", "job": {"id": job.pk, "resource_type": job.resource_type},
            "window": {"mode": window["mode"], "start_date": start, "end_date": end, "timezone": "Asia/Shanghai"},
            "schedule": {key: schedule.get(key) for key in ("timezone", "interval_minutes", "interval_offset_seconds", "catch_up")},
            "execution_mode": window.get("execution_mode", "night"),
            "is_enabled": job.is_enabled, "next_run_at": job.next_run_at,
            "order_limit": scope.get("warehouse_order_limit"),
            "budget_seconds": schedule.get("execution_budget_seconds"),
            "discovery": {key: state.get(key) for key in ("last_pk", "scan_exhausted", "blocked_in_pass", "last_pass_blocked", "last_scanned_at")},
            "runs": [{key: getattr(run, key) for key in ("id", "status", "started_at", "finished_at", "fetched_count", "failed_count", "error_code")} for run in runs],
            "warehouse_progress": warehouse_history_progress(job, user),
            "coverage_certified": False, "can_manage": False, "batches": [], "jobs": []}


def warehouse_history_progress(job, user):
    """Bounded metadata sample, filtered by warehouse visibility, never package payloads."""
    from collections import Counter
    from .models import WarehouseAuthorization
    from apps.sales_management.warehouse_order_models import OrderWarehouseLookup
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from apps.permissions.services import check_stored_business_read_permission, get_stored_business_read_scopes
    from apps.permissions.ui_p6_scopes import integration_values_allowed
    if user is None or not check_stored_business_read_permission(user, 'integrations.warehouse.view'):
        return {'warehouses': [], 'sampled_orders': 0, 'sample_limit': 5000, 'coverage_certified': False}
    auth = job.warehouse_authorization
    visible = {}
    if auth:
        for a in WarehouseAuthorization.objects.filter(tenant_id=job.tenant_id, status='active',
                warehouse__tenant_id=job.tenant_id, warehouse__status='active',
                warehouse__country_code__iexact=auth.warehouse.country_code).select_related('warehouse','integration_config'):
            if integration_values_allowed(user, 'integrations.warehouse.view', platform=a.provider,
                    environment=a.integration_config.environment, regions=[a.external_warehouse_region],
                    config_id=a.integration_config_id, warehouse_id=a.warehouse_id,
                    scope_resolver=get_stored_business_read_scopes):
                visible[a.pk] = a
    scope = job.sync_scope or {};window=scope.get('warehouse_window') or {}
    dates = {'history_november_2026': ('2026-11-01', '2026-11-30'),
             'history_september_2026': ('2026-09-01', '2026-09-30')}
    if window.get('mode') not in dates:
        raise ValidationError('不支持的历史出库冻结窗口。')
    start_date, end_date = dates[window['mode']]
    zone = ZoneInfo('Asia/Shanghai')
    start = datetime.fromisoformat(start_date).replace(tzinfo=zone)
    end = datetime.fromisoformat(end_date).replace(tzinfo=zone) + timedelta(days=1)
    rows = list(OrderWarehouseLookup.objects.filter(order__tenant_id=job.tenant_id,
        order__store_id__in=window.get('store_ids',[]),order__created_at_utc__gte=start,
        order__created_at_utc__lt=end).order_by('-checked_at','-id').values_list('checks',flat=True)[:5000])
    counts={pk:Counter() for pk in visible}
    for checks in rows:
        seen=set()
        for check in checks if isinstance(checks,list) else []:
            if not isinstance(check,dict): continue
            pk=check.get('authorization_id')
            if pk not in counts or pk in seen:continue
            seen.add(pk);state=check.get('status')
            if state in {'matched','not_found','unshipped','failed','blocked','cooling'}:counts[pk][state]+=1
    return {'warehouses':[{'authorization_id':pk,'warehouse_code':a.warehouse.code,
        'provider':a.provider,'counts':dict(counts[pk])} for pk,a in visible.items()],
        'sampled_orders':len(rows),'sample_limit':5000,'coverage_certified':False}
