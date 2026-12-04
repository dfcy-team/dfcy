from .object_storage import META_FIELDS, write_export, open_verified_export
import csv
import io
import json
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from apps.alerts.models import BusinessAlert, InventoryAlert
from apps.alerts.permissions import filter_business_alerts, filter_inventory_alerts
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import DataScopeDenied
from apps.common.security import sanitize_sensitive_data
from apps.finance.models import PlatformStatement
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.permissions.ui_p6_scopes import filter_report_exports, report_type_allowed, report_types_for_permission
from apps.products.models import ProductLifecycleReview
from apps.products.permissions import filter_lifecycle_reviews
from apps.replenishment.models import ReplenishmentRecommendation
from apps.replenishment.permissions import filter_recommendations

from .models import MetricAggregate, MetricDefinition, ReportExportAuditLog, ReportExportRequest
from .permissions import filter_analytics_aggregates, filter_authorized_metric_definitions


MAX_EXPORT_ROWS = 10000

REPORT_CATALOG = {
    ReportExportRequest.ReportType.ANALYTICS_SUMMARY: {
        "name": "Analytics summary",
        "required_permission": "analytics.view",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.INVENTORY_ALERTS: {
        "name": "Inventory alerts",
        "required_permission": "alerts.inventory.view",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.REPLENISHMENT: {
        "name": "Replenishment recommendations",
        "required_permission": "replenishment.view",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.LIFECYCLE: {
        "name": "Lifecycle reviews",
        "required_permission": "products.lifecycle.view",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.BUSINESS_ALERTS: {
        "name": "Business alerts",
        "required_permission": "alerts.business.view",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.FINANCE_SUMMARY: {
        "name": "Masked finance summary",
        "required_permission": "finance.export",
        "contains_sensitive_data": True,
    },
    ReportExportRequest.ReportType.SALES_DETAILS: {
        "name": "Sales details",
        "required_permission": "sales_management.export",
        "contains_sensitive_data": False,
    },
    ReportExportRequest.ReportType.SELF_SERVICE: {
        "name": "自助报表",
        "required_permission": "reports.view",
        "contains_sensitive_data": False,
    },
}

REPORT_FILTERS = {
    ReportExportRequest.ReportType.ANALYTICS_SUMMARY: {
        "metric_code": "metric_definition__metric_code",
        "period_start": "period_end__gt",
        "period_end": "period_start__lt",
    },
    ReportExportRequest.ReportType.INVENTORY_ALERTS: {
        "sku_id": "sku_id",
        "status": "status",
        "severity": "severity",
    },
    ReportExportRequest.ReportType.REPLENISHMENT: {"sku_id": "sku_id", "status": "status"},
    ReportExportRequest.ReportType.LIFECYCLE: {
        "sku_id": "sku_id",
        "status": "status",
        "recommended_stage": "recommended_stage",
    },
    ReportExportRequest.ReportType.BUSINESS_ALERTS: {
        "business_type": "business_type",
        "status": "status",
        "severity": "severity",
    },
    ReportExportRequest.ReportType.FINANCE_SUMMARY: {"currency": "currency"},
    ReportExportRequest.ReportType.SALES_DETAILS: {
        "store_id": "store_id",
        "store_ids": "store_id__in",
        "platform": "platform__platform_type",
        "platforms": "platform__platform_type__in",
        "region": "region",
        "regions": "region__in",
        "currency": "currency",
        "date_from": "created_at_utc__gte",
        "date_to": "created_at_utc__lt",
        "order_status": "normalized_status",
        "sku": "items__seller_sku",
        "sku_mode": None,
        "mapping_as_of": None,
        "source_sku": None,
    },
}

# These are the same saved-record filters used by the order workspace.
REPORT_FILTERS[ReportExportRequest.ReportType.SALES_DETAILS].update({key: None for key in (
    'status', 'order_statuses', 'unified_status', 'country', 'external_order_id',
    'order_no', 'order_exact', 'sku_exact', 'search', 'warehouse_id', 'warehouse_status',
    'internal_sku_id', 'exclude_cancelled', 'unmapped_only', 'has_refund_return',
    'refund_status', 'tk_order_type', 'reminder_id', 'include_summary', 'currency_basis',
)})



def _scope_snapshot(user, permission_code, resource_code=None):
    snapshot = [
        {"scope_type": item["scope_type"], "config": sanitize_sensitive_data(item.get("config") or {})}
        for item in get_permission_data_scopes(user, permission_code, resource_code=resource_code)
    ]
    return sorted(snapshot, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))


def _viewable_report_types(user):
    """Resolve metadata visibility from the same explicit policies as datasets.

    This adapter is for reports.view only. Creation/download scopes and source
    query filters remain independent and are never inferred from this list.
    """
    from .datasets import DATASETS, _report_resource, selected_permission
    from .scopes import report_scope

    cache = {}
    legacy_error = None
    try:
        allowed = report_types_for_permission(user, "reports.view", cache=cache)
        if allowed is None:
            return None
        allowed = set(allowed)
    except DataScopeDenied as exc:
        legacy_error = exc
        allowed = set()
    for dataset in DATASETS.values():
        resource = _report_resource(dataset)
        if not resource:
            continue
        inventory = resource == "reports.inventory"
        explicit, ids = report_scope(user, resource, "warehouse_ids" if inventory else "store_ids",
                                     dataset["report_type"], inventory=inventory, cache=cache)
        if not explicit or ids == set():
            continue
        try:
            selected_permission(user, dataset, permission_cache=cache)
        except PermissionDenied:
            continue
        allowed.update({dataset["report_type"], ReportExportRequest.ReportType.SELF_SERVICE})
    if legacy_error and not allowed:
        raise legacy_error
    return allowed


def report_catalog_for_user(user):
    allowed = _viewable_report_types(user)
    return [
        {
            "report_type": report_type,
            **metadata,
            "mode": "file_export" if report_type in {ReportExportRequest.ReportType.SALES_DETAILS, ReportExportRequest.ReportType.SELF_SERVICE} else "placeholder_export",
        }
        for report_type, metadata in REPORT_CATALOG.items()
        if (allowed is None or report_type in allowed)
        and check_user_permission(user, metadata["required_permission"])
    ]


def _source_queryset(user, report_type):
    if report_type == ReportExportRequest.ReportType.ANALYTICS_SUMMARY:
        definitions = filter_authorized_metric_definitions(
            user,
            MetricDefinition.objects.filter(tenant=user.tenant),
        )
        return filter_analytics_aggregates(
            user,
            MetricAggregate.objects.filter(tenant=user.tenant, metric_definition__in=definitions, is_formal=True),
        )
    if report_type == ReportExportRequest.ReportType.INVENTORY_ALERTS:
        return filter_inventory_alerts(user, InventoryAlert.objects.filter(tenant=user.tenant))
    if report_type == ReportExportRequest.ReportType.REPLENISHMENT:
        return filter_recommendations(user, ReplenishmentRecommendation.objects.filter(tenant=user.tenant))
    if report_type == ReportExportRequest.ReportType.LIFECYCLE:
        return filter_lifecycle_reviews(user, ProductLifecycleReview.objects.filter(tenant=user.tenant))
    if report_type == ReportExportRequest.ReportType.BUSINESS_ALERTS:
        return filter_business_alerts(user, BusinessAlert.objects.filter(tenant=user.tenant))
    if report_type == ReportExportRequest.ReportType.FINANCE_SUMMARY:
        return PlatformStatement.objects.filter(tenant=user.tenant)
    if report_type == ReportExportRequest.ReportType.SALES_DETAILS:
        from apps.commerce.models import SalesOrder
        from apps.sales_management.scopes import filter_sales_queryset

        return filter_sales_queryset(
            user,
            "sales_management.export",
            SalesOrder.objects.filter(tenant=user.tenant),
        )
    raise ValidationError("Unsupported report type.")


def _apply_filters(queryset, report_type, filters, *, user=None):
    allowed = REPORT_FILTERS[report_type]
    unsupported = set(filters) - set(allowed)
    if unsupported:
        raise ValidationError(f"Unsupported report filters: {', '.join(sorted(unsupported))}.")
    if report_type == ReportExportRequest.ReportType.SALES_DETAILS:
        return _apply_sales_detail_filters(queryset, filters, user=user)
    for key, value in filters.items():
        queryset = queryset.filter(**{allowed[key]: value})
    return queryset


def _apply_sales_detail_filters(queryset, filters, *, user=None):
    if user is not None:
        from types import SimpleNamespace
        from django.http import QueryDict
        from apps.sales_management.views import _apply_dimensions, filtered_order_records
        params = QueryDict('', mutable=True)
        for key, value in filters.items():
            if isinstance(value, list):
                value = ','.join(str(item) for item in value)
            if isinstance(value, bool):
                value = str(value).lower()
            params[key] = str(value)
        request = SimpleNamespace(user=user, query_params=params)
        if filters.get('regions'):
            from django.db.models import F, Value
            from django.db.models.functions import Coalesce, NullIf, Upper
            regions = filters['regions'] if isinstance(filters['regions'], list) else str(filters['regions']).split(',')
            queryset = queryset.annotate(report_country=Upper(Coalesce(NullIf(F('region'), Value('')), F('store__country_code')))).filter(report_country__in=[str(v).upper() for v in regions])
        selected = _apply_dimensions(queryset, request, date_field='created_at_utc')
        return filtered_order_records(request, selected).distinct()

    from apps.commerce.models import SalesOrderItem
    from apps.products.sku_aliases import filter_sku_codes, validate_sku_mode
    mode, mapping_date = filters.get("sku_mode", ""), filters.get("mapping_as_of", "")
    validate_sku_mode(mode, mapping_date)
    if (filters.get("sku") and mode) or filters.get("source_sku"):
        items = SalesOrderItem.objects.filter(sales_order__in=queryset)
        tenant_ids = list(queryset.values_list("tenant_id", flat=True)[:1])
        tenant_id = tenant_ids[0] if tenant_ids else 0
        if filters.get("sku"):
            items = filter_sku_codes(items, tenant_id=tenant_id, code=filters["sku"], mode=mode,
                store_field="sales_order__store_id", mapping_as_of=mapping_date)
        if filters.get("source_sku"):
            items = filter_sku_codes(items, tenant_id=tenant_id, code=filters["source_sku"], mode="source")
        queryset = queryset.filter(pk__in=items.values("sales_order_id"))
    for key, value in filters.items():
        if key in {"date_from", "date_to", "sku_mode", "mapping_as_of", "source_sku"} or (key == "sku" and mode):
            continue
        if key == "sku":
            queryset = queryset.filter(
                Q(items__seller_sku__icontains=value)
                | Q(items__internal_sku__sku_code__icontains=value)
            )
            continue
        queryset = queryset.filter(**{REPORT_FILTERS[ReportExportRequest.ReportType.SALES_DETAILS][key]: value})

    try:
        start_date = date.fromisoformat(filters["date_from"]) if filters.get("date_from") else None
        end_date = date.fromisoformat(filters["date_to"]) if filters.get("date_to") else None
    except (TypeError, ValueError) as exc:
        raise ValidationError("Sales export dates must use YYYY-MM-DD.") from exc
    if not start_date and not end_date:
        return queryset.distinct()

    from apps.masterdata.models import StoreMaster

    date_scope = Q(pk__in=[])
    stores = StoreMaster.objects.filter(pk__in=queryset.values_list("store_id", flat=True).distinct())
    for store in stores:
        try:
            store_timezone = ZoneInfo(store.timezone)
        except Exception as exc:
            raise ValidationError("A sales export store has an invalid timezone.") from exc
        branch = Q(store_id=store.id)
        if start_date:
            start = datetime.combine(start_date, time.min, tzinfo=store_timezone).astimezone(UTC)
            branch &= Q(created_at_utc__gte=start)
        if end_date:
            end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=store_timezone).astimezone(UTC)
            branch &= Q(created_at_utc__lt=end)
        date_scope |= branch
    return queryset.filter(date_scope).distinct()


def _write_audit(export_request, actor, action, result):
    log = ReportExportAuditLog(
        tenant=export_request.tenant,
        export_request=export_request,
        actor=actor,
        action=action,
        result=result,
    )
    log._export_service_write = True
    log.save()
    return log


def _reject_download(export_request, actor, result, exception):
    _write_audit(export_request, actor, ReportExportAuditLog.Action.DOWNLOAD, result)
    raise exception


SALES_EXPORT_COLUMNS = (
    "platform",
    "store_code",
    "external_order_id",
    "created_at_utc",
    "updated_at_utc",
    "normalized_status",
    "currency",
    "order_total_amount",
    "external_line_id",
    "seller_sku",
    "item_name",
    "quantity",
    "sale_unit_price",
    "line_total_amount",
)


def _safe_csv_value(value):
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def _sales_export_rows(queryset):
    orders = queryset.select_related("platform", "store").prefetch_related("items").order_by("created_at_utc", "id")
    for order in orders:
        items = list(order.items.all()) or [None]
        for item in items:
            yield {
                "platform": order.platform.platform_type,
                "store_code": order.store.code,
                "external_order_id": order.external_order_id,
                "created_at_utc": order.created_at_utc.isoformat(),
                "updated_at_utc": order.updated_at_utc.isoformat(),
                "normalized_status": order.normalized_status,
                "currency": order.currency,
                "order_total_amount": str(order.order_total_amount),
                "external_line_id": item.external_line_id if item else "",
                "seller_sku": item.seller_sku if item else "",
                "item_name": item.item_name_snapshot if item else "",
                "quantity": item.quantity if item else "",
                "sale_unit_price": str(item.sale_unit_price) if item else "",
                "line_total_amount": str(item.line_total_amount) if item else "",
            }


def _render_sales_export(queryset, file_format):
    rows = list(_sales_export_rows(queryset))
    if file_format == "txt":
        content = json.dumps(rows, ensure_ascii=False, indent=2, separators=(",", ": "))
        return f"\ufeff{content}\r\n".encode("utf-8")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=SALES_EXPORT_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _safe_csv_value(value) for key, value in row.items()})
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def _write_sales_export(export_request, queryset):
    content = _render_sales_export(queryset, export_request.file_format)
    write_export(export_request, content)
    # Keep the user-facing reference opaque and compatible with the existing
    # audited-export contract.  The actual file remains available through the
    # signed download grant backed by ``storage_key`` and ``file_sha256``.
    export_request.masked_file_reference = f"placeholder://report-export/{export_request.id}"
    export_request.expires_at = timezone.now() + timedelta(seconds=settings.REPORT_EXPORT_TTL_SECONDS)
    export_request._export_service_write = True
    export_request.save(update_fields=[*META_FIELDS, "masked_file_reference", "expires_at"])


def validate_export_access(user, report_type, permission_code="reports.export"):
    """Shared preflight for HTTP submission and background file creation."""
    if not user or not user.is_active or user.user_type != "internal" or not check_user_permission(user, permission_code):
        raise PermissionDenied("Report export permission is required.")
    metadata = REPORT_CATALOG.get(report_type)
    if metadata is None:
        raise ValidationError("Unsupported report type.")
    # General report exports carry report-type scope.  Feature-owned exports
    # (currently sales management) carry their own store/platform scope.
    try:
        allowed = permission_code != "reports.export" or report_type_allowed(user, permission_code, report_type)
    except DataScopeDenied as exc:
        raise DataScopeDenied(
            "报表导出数据范围配置不兼容，请联系管理员配置允许的报表类型。",
            error_code=exc.error_code,
        ) from exc
    if not allowed:
        raise DataScopeDenied(
            "The selected report type is outside the export data scope.",
            error_code=ErrorCode.DATA_SCOPE_FORBIDDEN,
        )
    if not check_user_permission(user, metadata["required_permission"]):
        raise PermissionDenied("The selected report type requires additional permission.")


@transaction.atomic
def create_export_request(*, user, report_type, filters, permission_code="reports.export", file_format="csv"):
    """Create a scoped export, with real files for sales detail exports."""
    validate_export_access(user, report_type, permission_code)
    if file_format not in {"csv", "txt"}:
        raise ValidationError("Export format must be csv or txt.")
    sanitized_filters = sanitize_sensitive_data(filters or {})
    if sanitized_filters != (filters or {}):
        raise ValidationError("Sensitive credentials are not allowed in report filters.")
    if report_type == ReportExportRequest.ReportType.SELF_SERVICE:
        return _create_self_service_export(user, sanitized_filters, permission_code, file_format)
    scope_snapshot = _scope_snapshot(user, permission_code)
    queryset = _apply_filters(_source_queryset(user, report_type), report_type, sanitized_filters, user=user)
    limited_count = queryset.values_list("pk", flat=True)[: MAX_EXPORT_ROWS + 1].count()
    rejected = limited_count > MAX_EXPORT_ROWS
    export_request = ReportExportRequest(
        tenant=user.tenant,
        report_type=report_type,
        requested_by=user,
        data_scope=scope_snapshot,
        source_scope={"sales_management.export": _scope_snapshot(user, "sales_management.export", "sales_management.sales")} if report_type == ReportExportRequest.ReportType.SALES_DETAILS else {},
        filters=sanitized_filters,
        status=ReportExportRequest.Status.REJECTED if rejected else ReportExportRequest.Status.COMPLETED,
        row_count=MAX_EXPORT_ROWS if rejected else limited_count,
        file_format=file_format,
        rejection_reason="row_limit_exceeded" if rejected else "",
        finished_at=timezone.now(),
    )
    export_request._export_service_write = True
    export_request.save()
    if not rejected and report_type == ReportExportRequest.ReportType.SALES_DETAILS:
        _write_sales_export(export_request, queryset)
    elif not rejected:
        export_request.masked_file_reference = f"placeholder://report-export/{export_request.id}"
        export_request._export_service_write = True
        export_request.save(update_fields=["masked_file_reference"])
    _write_audit(
        export_request,
        user,
        ReportExportAuditLog.Action.REQUEST,
        "rejected_row_limit" if rejected else "file_completed" if export_request.storage_key else "placeholder_completed",
    )
    return export_request


def visible_export_requests(user, permission_code="reports.view"):
    queryset = ReportExportRequest.objects.filter(tenant=user.tenant)
    queryset = queryset if user.is_superuser else queryset.filter(requested_by=user)
    if permission_code == "sales_management.export":
        return queryset.filter(report_type=ReportExportRequest.ReportType.SALES_DETAILS)
    if permission_code == "reports.view":
        try:
            return filter_report_exports(user, queryset, permission_code)
        except DataScopeDenied:
            # A catalog type is not sufficient to expose historical filters
            # and row counts. Only exact CURRENT dataset/source snapshots can
            # recover self-service history under explicit resource policies.
            _viewable_report_types(user)  # Invalid legacy with no valid replacement still raises.
            from .datasets import DATASETS, _report_resource
            visible = Q(pk__in=[])
            for name, dataset in DATASETS.items():
                if not _report_resource(dataset):
                    continue
                try:
                    _, _, snapshot = _self_service_access(user, {"dataset": name, **dataset["defaults"]})
                except PermissionDenied:
                    continue
                visible |= Q(report_type=ReportExportRequest.ReportType.SELF_SERVICE,
                             filters__config__dataset=name, source_scope=snapshot)
            return queryset.filter(visible)
    return filter_report_exports(user, queryset, permission_code)


@transaction.atomic
def log_export_view(*, export_request, actor):
    if export_request.tenant_id != actor.tenant_id:
        raise PermissionDenied("Export request is outside the current tenant.")
    if not actor.is_superuser and export_request.requested_by_id != actor.id:
        raise PermissionDenied("Export request belongs to another data scope.")
    return _write_audit(export_request, actor, ReportExportAuditLog.Action.VIEW, "metadata_only")


def create_download_grant(*, export_request, actor):
    if export_request.tenant_id != actor.tenant_id:
        raise PermissionDenied("Export request is outside the current tenant.")
    if not actor.is_superuser and export_request.requested_by_id != actor.id:
        raise PermissionDenied("Export request belongs to another data scope.")
    if not check_user_permission(actor, "reports.download"):
        _reject_download(
            export_request,
            actor,
            "denied_permission",
            PermissionDenied("Report download permission is required."),
        )
    try:
        allowed_download_scope = report_type_allowed(actor, "reports.download", export_request.report_type)
    except DataScopeDenied as exc:
        _reject_download(export_request, actor, "denied_download_scope", exc)
    if not allowed_download_scope:
        _reject_download(
            export_request,
            actor,
            "denied_report_scope",
            PermissionDenied("The selected report type is outside the download data scope."),
        )
    if export_request.status != ReportExportRequest.Status.COMPLETED:
        _reject_download(
            export_request,
            actor,
            "rejected_status",
            ValidationError("Only completed exports can be downloaded."),
        )
    metadata = REPORT_CATALOG[export_request.report_type]
    if not check_user_permission(actor, metadata["required_permission"]):
        _reject_download(
            export_request,
            actor,
            "denied_report_permission",
            PermissionDenied("The selected report type requires additional permission."),
        )
    try:
        if export_request.report_type == ReportExportRequest.ReportType.SELF_SERVICE:
            _validate_self_service_source(export_request, actor)
        elif export_request.report_type == ReportExportRequest.ReportType.SALES_DETAILS and export_request.storage_key:
            _validate_sales_detail_source(export_request, actor)
        else:
            _apply_filters(_source_queryset(actor, export_request.report_type), export_request.report_type, export_request.filters, user=actor)
    except (DataScopeDenied, PermissionDenied) as exc:
        _reject_download(export_request, actor, "denied_source_scope", exc)
    if not export_request.storage_key:
        audit = _write_audit(export_request, actor, ReportExportAuditLog.Action.DOWNLOAD, "placeholder_grant")
        return {
            "download_reference": export_request.masked_file_reference,
            "audit_id": audit.id,
            "expires_in_seconds": None,
            "placeholder_only": True,
        }
    if export_request.expires_at and export_request.expires_at <= timezone.now():
        _reject_download(export_request, actor, "expired", ValidationError("Export file has expired."))
    audit = _write_audit(export_request, actor, ReportExportAuditLog.Action.DOWNLOAD, "file_grant")
    token = signing.dumps(
        {"export_id": export_request.id, "tenant_id": actor.tenant_id, "user_id": actor.id, "audit_id": audit.id},
        salt="report-export-download",
        compress=True,
    )
    return {
        "download_reference": f"/api/report/exports/{export_request.id}/file/?token={token}",
        "audit_id": audit.id,
        "expires_in_seconds": 300,
        "placeholder_only": False,
    }


def resolve_export_file(*, export_request, actor, token):
    if (not actor.is_active or export_request.tenant_id != actor.tenant_id
            or (not actor.is_superuser and export_request.requested_by_id != actor.id)):
        raise PermissionDenied("Export request is outside the current account scope.")
    try:
        payload = signing.loads(token, salt="report-export-download", max_age=300)
    except signing.BadSignature as exc:
        raise PermissionDenied("Download grant is invalid or expired.") from exc
    expected = {
        "export_id": export_request.id,
        "tenant_id": actor.tenant_id,
        "user_id": actor.id,
    }
    if any(payload.get(key) != value for key, value in expected.items()):
        raise PermissionDenied("Download grant does not match the current user and tenant.")
    # Recheck after grant issuance as well: role changes invalidate file access.
    if not check_user_permission(actor, "reports.download") or not report_type_allowed(actor, "reports.download", export_request.report_type):
        raise PermissionDenied("Report download permission is required.")
    if export_request.report_type == ReportExportRequest.ReportType.SELF_SERVICE:
        _validate_self_service_source(export_request, actor)
    elif export_request.report_type == ReportExportRequest.ReportType.SALES_DETAILS:
        _validate_sales_detail_source(export_request, actor)
    if export_request.expires_at and export_request.expires_at <= timezone.now():
        raise ValidationError("Export file has expired.")
    return open_verified_export(export_request)


def _self_service_access(user, config):
    from .datasets import DATASETS, _report_resource, normalize_config, selected_permission
    normalized = normalize_config(config)
    dataset = DATASETS[normalized["dataset"]]
    source_permission = selected_permission(user, dataset)
    export_permission = "finance.export" if normalized["dataset"] in {"finance", "inventory_value"} else "sales_management.export" if normalized["dataset"] in {"sales", "sales_skus", "refunds", "sales_abc"} else None
    codes = sorted(set(["reports.view", "reports.export", source_permission, *dataset.get("extra_permissions", []), *([export_permission] if export_permission else [])]))
    for code in codes:
        if not check_user_permission(user, code) or not get_permission_data_scopes(user, code):
            raise PermissionDenied(f"需要 {code} 权限及数据范围。")
    # selected_permission already resolves typed legacy OR explicit report
    # resource policies. Rechecking legacy-only scope contradicts that decision.
    name = normalized["dataset"]
    resource = "commerce.inventory" if name in {"inventory", "inventory_value"} else "sales_management.sales" if name in {"sales", "sales_skus", "refunds", "sales_abc"} else None
    return normalized, export_permission, {
        code: _scope_snapshot(user, code, _report_resource(dataset) if code == "reports.view"
                              else resource if code == source_permission or code == "sales_management.export" else None)
        for code in codes
    }


def _validate_sales_detail_source(export_request, actor):
    code = "sales_management.export"
    current = {code: _scope_snapshot(actor, code, "sales_management.sales")}
    if not check_user_permission(actor, code) or not current[code] or current != export_request.source_scope:
        raise PermissionDenied("业务数据权限已变更，请按当前权限重新导出。")


def _validate_self_service_source(export_request, actor):
    _, _, current = _self_service_access(actor, export_request.filters["config"])
    if current != export_request.source_scope:
        raise PermissionDenied("业务数据权限已变更，请按当前权限重新导出。")


def _create_self_service_export(user, filters, permission_code, file_format):
    from types import SimpleNamespace
    from .datasets import query_dataset
    if set(filters) != {"config"} or permission_code != "reports.export":
        raise ValidationError("自助导出需提供已查询的报表配置。")
    config, export_scope, source_scope = _self_service_access(user, filters["config"])
    result = query_dataset(SimpleNamespace(user=user), config, limit=MAX_EXPORT_ROWS, use_cache=False, export_scope=export_scope)
    rejected = result["truncated"]
    export_rows = sum(len(row.get("children", [])) or 1 for row in result["rows"]) if config["dataset"] == "sales_abc" else len(result["rows"])
    export_request = ReportExportRequest(tenant=user.tenant, report_type=ReportExportRequest.ReportType.SELF_SERVICE, requested_by=user,
        data_scope=_scope_snapshot(user, permission_code), source_scope=source_scope, filters={"config": result["config"], "snapshot": {"metric_version": result["metric_version"], "mapping_version": result["mapping_version"], "computed_at": result["computed_at"].isoformat()}},
        status=ReportExportRequest.Status.REJECTED if rejected else ReportExportRequest.Status.COMPLETED,
        row_count=export_rows, file_format=file_format, rejection_reason="row_limit_exceeded" if rejected else "", finished_at=timezone.now())
    export_request._export_service_write = True
    export_request.save()
    if not rejected:
        if file_format == "txt":
            content = ("\ufeff" + json.dumps(result, ensure_ascii=False, default=str, indent=2)).encode("utf-8")
        else:
            stream = io.StringIO(newline="")
            writer = csv.writer(stream, lineterminator="\r\n")
            columns = list(result["columns"])
            if config["dataset"] == "sales_abc" and not any(column["key"] == "sku" for column in columns):
                columns.extend([{"key": "sku", "label": "新编码（SKU）", "kind": "dimension"}, {"key": "legacy_sku", "label": "旧编码（SKU）", "kind": "dimension"}])
            identity_titles = {"store_id": "店铺名称", "warehouse_id": "仓库名称", "sku": "商品名称", "internal_sku": "内部商品名称"}
            if config["dataset"] == "sales_abc":
                identity_titles.pop("sku", None)
            headers = []
            for column in columns:
                key = column["key"]
                headers.append("店铺编号" if key == "store_id" else column["label"])
                if key in identity_titles:
                    headers.append(identity_titles[key])
            writer.writerow(headers)
            source_rows = []
            for row in result["rows"]:
                if config["dataset"] == "sales_abc" and row.get("children"):
                    source_rows.extend({**{key: value for key, value in row.items() if key != "children"}, **child} for child in row["children"])
                else:
                    source_rows.append(row)
            for row in source_rows:
                values = []
                for column in columns:
                    key = column["key"]
                    value = row.get(key)
                    values.append(_safe_csv_value(value))
                    if key in identity_titles:
                        name = result.get("identity_names", {}).get(key, {}).get(str(value))
                        if not name:
                            name = result.get("dimension_labels", {}).get(key, {}).get(str(value))
                        values.append(_safe_csv_value(name or ("商品名称未维护" if key in {"sku", "internal_sku"} else "名称未维护")))
                writer.writerow(values)
            content = ("\ufeff" + stream.getvalue()).encode("utf-8")
        write_export(export_request, content)
        export_request.masked_file_reference = f"export://report-export/{export_request.pk}"
        export_request.expires_at = timezone.now() + timedelta(seconds=settings.REPORT_EXPORT_TTL_SECONDS)
        export_request._export_service_write = True
        export_request.save(update_fields=[*META_FIELDS, "masked_file_reference", "expires_at"])
    _write_audit(export_request, user, ReportExportAuditLog.Action.REQUEST, "rejected_row_limit" if rejected else "file_completed")
    return export_request
