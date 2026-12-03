"""Scoped read-only warehouse observations and disabled-task query configuration."""
from django.db import transaction
from django.db.models import Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from apps.common.responses import success_response
from apps.permissions.api_permissions import IsIntegrationViewer, IsIntegrationManager
from apps.commerce.models import WarehouseDocument
from .models import SyncJob, SyncCursor, SyncCheckpoint, SyncRun, IntegrationAuditLog
from .ads_subject import filter_sync_jobs
from .hualei_document_contract import DOCUMENT_RESOURCES, document_scope

HEADER_FIELDS = ("id", "warehouse_id", "kind", "external_id", "reference_no", "warehouse_code",
    "status_code", "status_name", "inbound_type", "transfer_warehouse_code", "transfer_shipway_code",
    "fba_warehouse_code", "shipway_code", "tracking_reference_masked", "shipped", "created_time_raw",
    "updated_time_raw", "finished_time_raw", "query_reference_no", "observed_at", "coverage", "source_run_id")
LINE_FIELDS = ("position", "source_sku", "wms_sku", "customer_sku", "box_no", "customer_box_no",
    "quantity", "received_quantity", "internal_sku_id", "mapping_rule")


def _documents(request):
    jobs = filter_sync_jobs(request.user, SyncJob.objects.filter(tenant=request.user.tenant), "integrations.view")
    return WarehouseDocument.objects.filter(tenant=request.user.tenant, source_run__sync_job_id__in=jobs.values("pk"))


@api_view(["GET"])
@permission_classes([IsIntegrationViewer])
def collection(request):
    if set(request.query_params) - {"category", "warehouse_id", "q", "page"}:
        raise ValidationError("单据查询参数无效。")
    category = request.query_params.get("category", "inbound")
    if category not in {"inbound", "transfer_inbound", "platform_shipment"}:
        raise ValidationError("单据分类无效。")
    queryset = _documents(request)
    if category == "platform_shipment":
        queryset = queryset.filter(kind=category)
    else:
        queryset = queryset.filter(kind="inbound", inbound_type=2 if category == "transfer_inbound" else 1)
    try:
        page = int(request.query_params.get("page", 1))
        warehouse_id = int(request.query_params["warehouse_id"]) if "warehouse_id" in request.query_params else None
    except (TypeError, ValueError):
        raise ValidationError("页码或仓库编号无效。") from None
    if not 1 <= page <= 10000 or (warehouse_id is not None and warehouse_id <= 0):
        raise ValidationError("页码或仓库编号超出范围。")
    if warehouse_id:
        queryset = queryset.filter(warehouse_id=warehouse_id)
    query = request.query_params.get("q", "").strip()
    if len(query) > 160:
        raise ValidationError("单号查询过长。")
    if query:
        queryset = queryset.filter(Q(external_id__icontains=query) | Q(reference_no__icontains=query) | Q(query_reference_no__icontains=query))
    return success_response({"count": queryset.count(), "page": page,
        "results": list(queryset.order_by("-observed_at", "-id").values(*HEADER_FIELDS)[(page-1)*50:page*50]),
        "source_timezone_confirmed": False, "transfer_coverage": "inbound_only_full_transfer_pending",
        "platform_shipments": "reference_lookup_only"})


@api_view(["GET"])
@permission_classes([IsIntegrationViewer])
def detail(request, pk):
    from django.shortcuts import get_object_or_404
    with transaction.atomic():
        document = get_object_or_404(_documents(request).select_for_update(), pk=pk)
        result = {field: getattr(document, field) for field in HEADER_FIELDS}
        result["lines"] = list(document.lines.order_by("position").values(*LINE_FIELDS))
        return success_response(result)


@api_view(["PUT"])
@permission_classes([IsIntegrationManager])
def query_scope(request, pk):
    from django.shortcuts import get_object_or_404
    if not isinstance(request.data, dict) or set(request.data) != {"document_query", "expected_updated_at"}:
        raise ValidationError("须提交查询范围及任务版本。")
    with transaction.atomic():
        jobs = filter_sync_jobs(request.user, SyncJob.objects.filter(tenant=request.user.tenant), "integrations.manage")
        job = get_object_or_404(jobs.select_for_update(), pk=pk)
        if job.integration_config.platform != "hualei_wms" or job.resource_type not in DOCUMENT_RESOURCES:
            raise ValidationError("该任务不支持华磊单据查询。")
        from .history_schedule import blocking_runs
        from django.utils import timezone
        if blocking_runs(SyncRun.objects.filter(sync_job=job, status__in=[SyncRun.Status.QUEUED, SyncRun.Status.RUNNING]), timezone.now()).exists():
            raise ValidationError("任务正在排队或运行，请等待执行结束。")
        if job.is_enabled or job.status != SyncJob.Status.DISABLED or job.lock_expires_at or job.next_run_at:
            raise ValidationError("请先停用任务并等待执行结束后修改范围。")
        from django.utils.dateparse import parse_datetime
        expected = request.data["expected_updated_at"]
        try:
            expected = parse_datetime(expected) if isinstance(expected, str) else None
        except ValueError:
            expected = None
        if expected is None or timezone.is_naive(expected) or job.updated_at != expected:
            raise ValidationError("任务已变化，请刷新后重试。")
        scope = document_scope(job.resource_type, request.data["document_query"], allow_incomplete=True)
        # A new scope starts from the first query; prior run cursors remain immutable audit records.
        SyncCursor.objects.filter(tenant=job.tenant, sync_job=job, cursor_key="default").delete()
        SyncCheckpoint.objects.filter(tenant=job.tenant, sync_job=job).delete()
        job.sync_scope = {"execution_mode": "live_readonly", "documents": scope}
        job.max_retry_count = 0
        job.save(update_fields=["sync_scope", "max_retry_count", "updated_at"])
        IntegrationAuditLog.objects.create(tenant=job.tenant, integration_config=job.integration_config,
            actor=request.user, action="warehouse_document_query_changed", result="success",
            masked_detail={"job_id": job.pk, "resource_type": job.resource_type, "query_keys": sorted(scope),
                "reference_count": len(scope.get("order_numbers", [])), "is_enabled": False})
        return success_response({"job_id": job.pk, "document_query": scope, "updated_at": job.updated_at.isoformat(), "is_enabled": False})
