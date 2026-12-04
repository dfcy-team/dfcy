from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import BigIntegerField, Case, Count, Exists, F, Max, Min, OuterRef, Prefetch, Q, Subquery, Sum, Value, When, Window
from django.db.models.functions import Coalesce, NullIf, RowNumber, TruncDate, Upper
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.commerce.models import InventorySnapshot, RefundReturn, RefundReturnItem, SalesOrder, SalesOrderItem
from apps.common.responses import paginated_data, success_response
from apps.integrations.models import (
    APIDataQualityCheck,
    MarketplaceStoreAuthorization,
    MarketplaceStoreMapping,
    SyncJob,
    SyncCursor,
    SyncRun,
)
from apps.masterdata.models import PlatformMaster, StoreMaster, WarehouseMaster
from apps.listings.models import PlatformProductDetail
from apps.permissions.api_permissions import DeclaredApplicationPermission
from apps.permissions.services import check_user_permission, get_permission_data_scopes
from apps.reports.export_services import create_export_request, visible_export_requests

from .currency_conversion import convert_sales_payload
from .inventory_queries import prefer_inventory_cover
from .scopes import (
    filter_inventory_queryset,
    filter_quality_queryset,
    filter_quality_store_queryset,
    filter_sales_queryset,
    filter_sync_job_queryset,
)
from .reporting import _local_day_expression, business_daily_rows, order_daily_rows, order_report_groups, sku_report
from apps.products.models import ProductSKU
from apps.products.sku_aliases import filter_sku_codes, latest_identity_inventory, validate_sku_mode
from .serializers import (
    DataQualityIssueSerializer,
    InventorySnapshotSerializer,
    SalesExportRequestSerializer,
    SalesOrderDetailSerializer,
    SalesOrderSerializer,
    SalesOrderWorkspaceSerializer,
    SalesReturnSerializer,
    SyncSourceSerializer,
)


ZERO = Decimal("0")


def _sales_item_images(queryset, order_path):
    """Attach the exact tenant/platform/store/variant image in one query."""
    return queryset.annotate(
        platform_image_url=Subquery(
            PlatformProductDetail.objects.filter(
                tenant_id=OuterRef(f"{order_path}__tenant_id"),
                platform_id=OuterRef(f"{order_path}__platform_id"),
                store_id=OuterRef(f"{order_path}__store_id"),
                platform_variant_id=OuterRef("platform_variant_id"),
            ).exclude(platform_variant_id="").values("platform_image_url")[:1]
        )
    )


def _pagination(request):
    try:
        page = max(1, int(request.query_params.get("page", 1)))
        page_size = min(100, max(1, int(request.query_params.get("page_size", 20))))
    except (TypeError, ValueError) as exc:
        raise ValidationError("Invalid pagination values.") from exc
    return page, page_size


def _paginated_rows(request, rows):
    page, page_size = _pagination(request)
    count = len(rows)
    start = (page - 1) * page_size
    if start >= count and count:
        raise ValidationError("Requested page does not exist.")

    def page_url(target):
        if target is None:
            return None
        params = request.query_params.copy()
        params["page"] = target
        params["page_size"] = page_size
        return request.build_absolute_uri(f"{request.path}?{params.urlencode()}")

    end = start + page_size
    return {
        "count": count,
        "next": page_url(page + 1) if end < count else None,
        "previous": page_url(page - 1) if page > 1 else None,
        "results": rows[start:end],
    }


def _parse_date(value, field_name):
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError) as exc:
        raise ValidationError({field_name: "Expected an ISO date."}) from exc


def _apply_dimensions(queryset, request, *, date_field=None, region_field="region"):
    platforms = [value.strip() for value in request.query_params.get("platforms", "").split(",") if value.strip()]
    store_ids = [value.strip() for value in request.query_params.get("store_ids", "").split(",") if value.strip()]
    if any(not value.isascii() or not value.isdecimal() or int(value) <= 0 or int(value) > 9223372036854775807 for value in store_ids):
        raise ValidationError({"store_ids": "Store IDs must be positive integers separated by commas."})
    if platforms:
        queryset = queryset.filter(platform__platform_type__in=platforms)
    if store_ids:
        queryset = queryset.filter(store_id__in=store_ids)
    if request.query_params.get("platform"):
        queryset = queryset.filter(platform__platform_type=request.query_params["platform"])
    region = request.query_params.get("region") or request.query_params.get("country")
    if region and region_field:
        if region_field == "region":
            # Match the country label used by report grouping and its drill links.
            queryset = queryset.annotate(report_country=Upper(Coalesce(NullIf(F("region"), Value("")), F("store__country_code")))).filter(report_country=str(region).upper())
        else:
            queryset = queryset.filter(**{region_field: region})
    if request.query_params.get("store_id"):
        queryset = queryset.filter(store_id=request.query_params["store_id"])
    if request.query_params.get("currency"):
        queryset = queryset.filter(currency=str(request.query_params["currency"]).upper())
    if not date_field:
        return queryset

    start_date = _parse_date(
        request.query_params.get("date_from") or request.query_params.get("period_start"),
        "date_from",
    )
    end_date = _parse_date(
        request.query_params.get("date_to") or request.query_params.get("period_end"),
        "date_to",
    )
    if not start_date and not end_date:
        return queryset
    stores = StoreMaster.objects.filter(tenant=request.user.tenant)
    if store_ids:
        stores = stores.filter(pk__in=store_ids)
    if request.query_params.get("store_id"):
        stores = stores.filter(pk=request.query_params["store_id"])
    date_groups = {}
    for store in stores:
        try:
            store_tz = ZoneInfo(store.timezone)
        except Exception as exc:
            raise ValidationError({"store_id": "Store timezone is invalid."}) from exc
        local_start = None
        local_end = None
        if start_date:
            local_start = datetime.combine(start_date, time.min, tzinfo=store_tz).astimezone(UTC)
        if end_date:
            local_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=store_tz).astimezone(UTC)
        date_groups.setdefault((local_start, local_end), []).append(store.id)
    date_scope = Q(pk__in=[])
    for (local_start, local_end), grouped_store_ids in date_groups.items():
        branch = Q(store_id__in=grouped_store_ids)
        if local_start:
            branch &= Q(**{f"{date_field}__gte": local_start})
        if local_end:
            branch &= Q(**{f"{date_field}__lt": local_end})
        date_scope |= branch
    return queryset.filter(date_scope)


def _decimal_string(value):
    normalized = format(Decimal(value or 0).normalize(), "f")
    return "0" if normalized == "-0" else normalized


def _metric(code, label, value, unit, definition):
    return {"code": code, "label": label, "value": None if value is None else _decimal_string(value), "unit": unit, "definition": definition}


def _scoped_order_facts(request, permission_code):
    scoped = SalesOrder.objects.filter(tenant=request.user.tenant)
    scoped = filter_sales_queryset(request.user, permission_code, scoped, permission_cache=getattr(request, "_permission_resolution_cache", None))
    return _apply_dimensions(scoped, request, date_field="created_at_utc")


def _scoped_orders(request, permission_code):
    scoped = _scoped_order_facts(request, permission_code)
    # Keep fact selection separate from presentation joins to retain date/store index access.
    return SalesOrder.objects.filter(pk__in=Subquery(scoped.order_by().values("pk"))).select_related(
        "platform", "store", "authorization", "internal_sync_batch__source"
    )


def _scoped_refunds(request, permission_code):
    queryset = RefundReturn.objects.filter(tenant=request.user.tenant).select_related(
        "platform", "store", "source_run__sync_job__integration_config", "sales_order"
    )
    queryset = filter_sales_queryset(
        request.user,
        permission_code,
        queryset,
        {
            "store_ids": "store_id",
            "platforms": "platform__platform_type",
            "regions": "store__country_code",
        },
        permission_cache=getattr(request, "_permission_resolution_cache", None),
    )
    queryset = _apply_dimensions(
        queryset,
        request,
        date_field="requested_at_utc",
        region_field=None,
    )
    region = request.query_params.get("region") or request.query_params.get("country")
    if region:
        queryset = queryset.filter(
            Q(sales_order__region=region)
            | Q(sales_order__isnull=True, store__country_code=region)
        )
    return queryset


def _order_linked_refunds(tenant_id):
    return RefundReturn.objects.filter(
        tenant_id=tenant_id,
        store_id=F("sales_order__store_id"),
        platform_id=F("sales_order__platform_id"),
    )


def _currency_summary(orders, refunds, original_dimensions=False):
    refunds = refunds.filter(normalized_status="completed")
    valid_orders = orders.exclude(normalized_status="cancelled")
    rows = {}
    for row in orders.values("currency").annotate(
        orders=Count("id"),
        gross=Coalesce(Sum("order_total_amount", filter=~Q(normalized_status="cancelled")), ZERO),
        valid_orders=Count("id", filter=~Q(normalized_status="cancelled")),
        cancelled_orders=Count("id", filter=Q(normalized_status="cancelled")),
        refreshed_at=Max("updated_at_utc"),
    ):
        rows[row["currency"]] = {
            "currency": row["currency"],
            "gross": row["gross"],
            "orders": row["orders"],
            "valid_orders": row["valid_orders"],
            "cancelled_orders": row["cancelled_orders"],
            "units": 0,
            "refunds": ZERO,
            "refreshed_at": row["refreshed_at"],
        }
    unit_orders = valid_orders
    for row in SalesOrderItem.objects.filter(sales_order__in=unit_orders).values("currency").annotate(units=Sum("quantity")):
        rows.setdefault(row["currency"], {"currency": row["currency"], "gross": ZERO, "orders": 0, "valid_orders": 0, "cancelled_orders": 0, "units": 0, "refunds": ZERO, "refreshed_at": None})["units"] = row["units"] or 0
    for row in refunds.values("currency").annotate(refunds=Coalesce(Sum("refund_amount"), ZERO), refreshed_at=Max("updated_at_utc")):
        target = rows.setdefault(row["currency"], {"currency": row["currency"], "gross": ZERO, "orders": 0, "valid_orders": 0, "cancelled_orders": 0, "units": 0, "refunds": ZERO, "refreshed_at": None})
        target["refunds"] = row["refunds"]
        target["refreshed_at"] = max(filter(None, (target["refreshed_at"], row["refreshed_at"])), default=None)
    return [rows[key] for key in sorted(rows)]


def _currency_metrics(row):
    gross = Decimal(row["gross"] or 0)
    refunds = Decimal(row["refunds"] or 0)
    net = gross - refunds
    orders = int(row["orders"] or 0)
    return [
        _metric("gross_sales", "非取消订单销售额", gross, row["currency"], "按币种汇总的非取消订单总金额。"),
        _metric("net_sales", "退款后销售额", net, row["currency"], "订单金额扣除已完成退款金额。"),
        _metric("order_count", "订单数", orders, "orders", "去重后的销售订单数。"),
        _metric("valid_order_count", "有效订单数", row["valid_orders"], "orders", "不含已取消订单。"),
        _metric("cancelled_order_count", "取消订单数", row["cancelled_orders"], "orders", "标准状态为已取消的订单数。"),
        _metric("units_sold", "非取消商品销量", row["units"], "units", "不含取消订单的商品数量。"),
        _metric("average_order_value", "非取消订单均额", (gross / row["valid_orders"]).quantize(Decimal("0.01")) if row["valid_orders"] else None, row["currency"], "非取消订单销售额除以非取消订单数。"),
        _metric("refund_amount", "已完成退款金额", refunds, row["currency"], "仅标准状态 completed；不包含申请或 accepted 状态。"),
        _metric("refund_rate", "退款金额占比", refunds / gross if gross else None, "ratio", "退款金额除以订单金额。"),
    ]


def _store_rows(orders, refunds, original_dimensions=False):
    all_orders = orders
    if not original_dimensions:
        refunds = refunds.filter(normalized_status="completed")
        orders = orders.exclude(normalized_status="cancelled")
    rows = {}
    dimensions = (
        "store_id",
        "store__code",
        "store__name",
        "platform__platform_type",
        "region",
        "currency",
    )
    gross_sales = (
        Sum("order_total_amount", filter=~Q(normalized_status="cancelled"))
        if original_dimensions
        else Sum("order_total_amount")
    )
    for row in orders.values(*dimensions).annotate(
        gross_sales=Coalesce(gross_sales, ZERO),
        order_count=Count("id"),
        valid_order_count=Count("id", filter=~Q(normalized_status="cancelled")),
        cancelled_order_count=Count("id", filter=Q(normalized_status="cancelled")),
        cancelled_amount=Coalesce(Sum("order_total_amount", filter=Q(normalized_status="cancelled")), ZERO),
        source_alias=Max("authorization__account_alias"),
        source_updated_at=Max("updated_at_utc"),
    ):
        key = tuple(row[field] for field in dimensions)
        rows[key] = {**row, "units_sold": 0, "refund_amount": ZERO, "has_refund": False}
    item_orders = all_orders.exclude(normalized_status="cancelled")
    for row in SalesOrderItem.objects.filter(sales_order__in=item_orders).values(
        "sales_order__store_id", "sales_order__store__code", "sales_order__store__name",
        "sales_order__platform__platform_type", "sales_order__region", "currency"
    ).annotate(units_sold=Sum("quantity")):
        key = (
            row["sales_order__store_id"], row["sales_order__store__code"],
            row["sales_order__store__name"], row["sales_order__platform__platform_type"],
            row["sales_order__region"], row["currency"]
        )
        if key in rows:
            rows[key]["units_sold"] = row["units_sold"] or 0
    for row in refunds.values(
        "store_id",
        "store__code",
        "store__name",
        "store__country_code",
        "platform__platform_type",
        "source_run__sync_job__integration_config__account_alias",
        "sales_order__region",
        "currency",
    ).annotate(
        refund_amount=Coalesce(Sum("refund_amount", filter=Q(normalized_status="completed")), ZERO),
        refund_case_count=Count("id"),
        source_updated_at=Max("updated_at_utc"),
    ):
        region = row["sales_order__region"] or row["store__country_code"]
        key = (
            row["store_id"],
            row["store__code"],
            row["store__name"],
            row["platform__platform_type"],
            region,
            row["currency"],
        )
        target = rows.setdefault(
            key,
            {
                "store_id": row["store_id"],
                "store__code": row["store__code"],
                "store__name": row["store__name"],
                "platform__platform_type": row["platform__platform_type"],
                "source_alias": row["source_run__sync_job__integration_config__account_alias"],
                "region": region,
                "currency": row["currency"],
                "gross_sales": ZERO,
                "order_count": 0,
                "units_sold": 0,
                "refund_amount": ZERO,
                "has_refund": False,
                "source_updated_at": row["source_updated_at"],
            },
        )
        target["refund_amount"] += row["refund_amount"]
        target["refund_case_count"] = target.get("refund_case_count", 0) + row["refund_case_count"]
        target["has_refund"] = True
        target["source_updated_at"] = max(
            filter(None, (target["source_updated_at"], row["source_updated_at"])),
            default=None,
        )
    output = []
    for row in rows.values():
        gross = Decimal(row["gross_sales"] or 0)
        refund = Decimal(row["refund_amount"] or 0)
        orders_count = int(row["order_count"] or 0)
        output.append({
            "store_id": row["store_id"],
            "store_code": row["store__code"],
            "store_name": row["store__name"],
            "source_alias": row.get("source_alias") or row["store__code"],
            "platform": row["platform__platform_type"],
            "region": row["region"],
            "currency": row["currency"],
            "gross_sales": _decimal_string(gross),
            "net_sales": _decimal_string(gross - refund),
            "order_count": orders_count,
            "valid_order_count": row.get("valid_order_count", 0),
            "cancelled_order_count": row.get("cancelled_order_count", 0),
            "cancelled_amount": _decimal_string(row.get("cancelled_amount", ZERO)),
            "refund_case_count": row.get("refund_case_count", 0),
            "units_sold": int(row["units_sold"] or 0),
            "average_order_value": _decimal_string(
                gross / int(row.get("valid_order_count", 0))
                if row.get("valid_order_count", 0) else 0
            ) if row.get("valid_order_count", 0) else None,
            "refund_amount": None if original_dimensions and not row["has_refund"] else _decimal_string(refund),
            "refund_rate": _decimal_string(refund / gross) if gross else None,
            "quality": "healthy",
            "source_updated_at": row["source_updated_at"],
        })
    if original_dimensions:
        platform_order = {"tiktok": 0, "shopee": 1}
        region_order = {"TH": 0, "MY": 1, "PH": 2}
        return sorted(
            output,
            key=lambda item: (
                platform_order.get(item["platform"], 99),
                region_order.get(item["region"], 99),
                item["store_name"],
            ),
        )
    return sorted(output, key=lambda item: (item["currency"], Decimal(item["net_sales"])), reverse=True)


def _sku_rows(orders, refunds, original_dimensions=False):
    if not original_dimensions:
        orders = orders.exclude(normalized_status="cancelled")
    rows = {}
    items = SalesOrderItem.objects.filter(sales_order__in=orders)
    for row in items.values(
        "sales_order_id",
        "sales_order__store_id",
        "sales_order__store__name",
        "sales_order__platform__platform_type",
        "sales_order__region",
        "internal_spu__spu_code",
        "internal_sku__sku_code",
        "seller_sku",
        "platform_product_id",
        "platform_variant_id",
        "item_name_snapshot",
        "currency",
    ).annotate(units_sold=Sum("quantity"), gross_sales=Coalesce(Sum("line_total_amount"), ZERO), order_count=Count("sales_order_id", distinct=True)):
        sku = row["internal_sku__sku_code"] or row["seller_sku"]
        key = (row["sales_order__store_id"], sku, row["currency"])
        entry = {
            "spu": row["internal_spu__spu_code"] or "",
            "sku": sku,
            "internal_sku": row["internal_sku__sku_code"],
            "seller_sku": row["seller_sku"],
            "platform_product_id": row["platform_product_id"],
            "platform_variant_id": row["platform_variant_id"],
            "mapping_status": "mapped" if row["internal_sku__sku_code"] else "unmapped",
            "product_name": row["item_name_snapshot"],
            "store_id": row["sales_order__store_id"],
            "store_name": row["sales_order__store__name"],
            "platform": row["sales_order__platform__platform_type"],
            "region": row["sales_order__region"],
            "currency": row["currency"],
            "units_sold": row["units_sold"] or 0,
            "gross_sales": row["gross_sales"],
            "order_count": row["order_count"],
            "refund_units": 0,
            "refund_amount": ZERO,
        }
        if key not in rows:
            rows[key] = {**entry, "_order_ids": set(), "_seller_skus": set()}
        else:
            rows[key]["units_sold"] += entry["units_sold"]
            rows[key]["gross_sales"] += entry["gross_sales"]
            for field in ("seller_sku", "platform_product_id", "platform_variant_id", "product_name"):
                if rows[key][field] != entry[field]:
                    rows[key][field] = ""
        rows[key]["_order_ids"].add(row["sales_order_id"])
        rows[key]["_seller_skus"].add(row["seller_sku"])
        rows[key]["order_count"] = len(rows[key]["_order_ids"])
    refund_facts = refunds if original_dimensions else refunds.filter(normalized_status="completed")
    refund_items = RefundReturnItem.objects.filter(refund_return__in=refund_facts)
    for row in refund_items.values(
        "refund_return__store_id",
        "refund_return__store__name",
        "refund_return__platform__platform_type",
        "refund_return__sales_order__region",
        "refund_return__store__country_code",
        "internal_sku__sku_code",
        "seller_sku",
        "item_name_snapshot",
        "currency",
    ).annotate(
        refund_units=Sum("quantity"), refund_amount=Coalesce(Sum("refund_amount", filter=(
            Q(source_details__refund_amount_basis__isnull=True) | ~Q(source_details__refund_amount_basis='unverified'))), ZERO),
        unverified_refund_lines=Count('id', filter=Q(source_details__refund_amount_basis='unverified'))
    ):
        sku = row["internal_sku__sku_code"] or row["seller_sku"]
        key = (row["refund_return__store_id"], sku, row["currency"])
        target = rows.setdefault(
            key,
            {
                "spu": "",
                "sku": sku,
                "internal_sku": row["internal_sku__sku_code"],
                "seller_sku": row["seller_sku"],
                "platform_product_id": "",
                "platform_variant_id": "",
                "mapping_status": "mapped" if row["internal_sku__sku_code"] else "unmapped",
                "product_name": row["item_name_snapshot"],
                "store_id": row["refund_return__store_id"],
                "store_name": row["refund_return__store__name"],
                "platform": row["refund_return__platform__platform_type"],
                "region": row["refund_return__sales_order__region"]
                or row["refund_return__store__country_code"],
                "currency": row["currency"],
                "units_sold": 0,
                "gross_sales": ZERO,
                "order_count": 0,
                "refund_units": 0,
                "refund_amount": ZERO,
            },
        )
        target["refund_units"] += row["refund_units"] or 0
        target["refund_amount"] += row["refund_amount"]
        target['unverified_refund_lines'] = target.get('unverified_refund_lines', 0) + row['unverified_refund_lines']
        target.setdefault("_seller_skus", set()).add(row["seller_sku"])
    output = []
    for row in rows.values():
        row.pop("_order_ids", None)
        row["seller_sku"] = " / ".join(sorted(filter(None, row.pop("_seller_skus", ()))))
        gross = Decimal(row["gross_sales"] or 0)
        refund_amount = Decimal(row["refund_amount"] or 0)
        units = int(row["units_sold"] or 0)
        refund_units = int(row["refund_units"] or 0)
        output.append({
            **row,
            "gross_sales": _decimal_string(gross),
            "net_sales": None if row.get('unverified_refund_lines') else _decimal_string(gross - refund_amount),
            "refund_amount": None if row.get('unverified_refund_lines') else _decimal_string(refund_amount),
            "refund_rate": _decimal_string(Decimal(refund_units) / units) if units else None,
        })
    if original_dimensions:
        return sorted(output, key=lambda item: (int(item["units_sold"]), Decimal(item["gross_sales"])), reverse=True)
    return sorted(output, key=lambda item: (item["currency"], Decimal(item["gross_sales"])), reverse=True)


def _trend_rows(orders, refunds, *, daily=None):
    if daily is None:
        daily = order_daily_rows(orders, refunds)
    return [
        {"date": row["date"], "currency": row["currency"], "order_count": row["order_count"],
         **{key: _decimal_string(row[key]) for key in ("gross_sales", "refund_amount", "net_sales")}}
        for row in reversed(daily)
    ]


def _analytics_trend_rows(orders, refunds, *, daily=None):
    rows = {}
    for source in _trend_rows(orders, refunds, daily=daily):
        target = rows.setdefault(source["date"], {"date": source["date"], "order_count": 0,
            "gross_sales": {}, "refund_amount": {}, "net_sales": {}})
        target["order_count"] += source["order_count"]
        for key in ("gross_sales", "refund_amount", "net_sales"):
            target[key][source["currency"]] = source[key]
    return [rows[key] for key in sorted(rows)]


def _parse_boolean(value, field_name):
    if value in (None, ""):
        return None
    normalized = str(value).lower()
    if normalized in {"true", "1"}:
        return True
    if normalized in {"false", "0"}:
        return False
    raise ValidationError({field_name: "Expected true or false."})


class CommerceFiltersView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        return success_response(commerce_filters_payload(request, self.read_permission_code))


def _overview_filter_catalog(request, permission_code):
    orders = _scoped_order_facts(request, permission_code)
    dimensions = list(orders.order_by().values_list("store_id", "platform_id").distinct())
    store_ids = {store_id for store_id, _ in dimensions}
    platform_ids = {platform_id for _, platform_id in dimensions}
    platforms = dict(PlatformMaster.objects.filter(
        tenant_id=request.user.tenant_id, pk__in=platform_ids,
    ).values_list("pk", "platform_type"))
    store_rows = StoreMaster.objects.filter(tenant_id=request.user.tenant_id, pk__in=store_ids).in_bulk()
    scope = {(store_id, platforms[platform_id]) for store_id, platform_id in dimensions
             if store_id in store_rows and platform_id in platforms}
    stores = [
        {"id": store_id, "code": store_rows[store_id].code, "name": store_rows[store_id].name,
         "region": store_rows[store_id].country_code, "platform": platform}
        for store_id, platform in sorted(scope, key=lambda pair: (store_rows[pair[0]].code, pair[1]))
    ]
    currency_orders = orders
    if any(store_id not in store_rows or platform_id not in platforms for store_id, platform_id in dimensions):
        currency_orders = orders.filter(store_id__in=store_rows, platform_id__in=platforms)
    return {
        "platforms": sorted({row["platform"] for row in stores}),
        "stores": stores,
        "currencies": list(currency_orders.order_by("currency").values_list("currency", flat=True).distinct()),
    }


def commerce_filters_payload(request, permission_code):
    if permission_code == "analytics.view" and request.query_params.get("catalog") == "overview":
        return _overview_filter_catalog(request, permission_code)
    if request.query_params.get("catalog") == "sales":
        from .filter_catalog import sales_filter_catalog
        orders = _scoped_order_facts(request, permission_code)
        refunds = _scoped_refunds(request, permission_code)
        sync_jobs = filter_sync_job_queryset(
            request.user, permission_code,
            SyncJob.objects.filter(tenant=request.user.tenant),
        )
        return sales_filter_catalog(orders, refunds, sync_jobs)
    orders = _scoped_orders(request, permission_code)
    stores = orders.values(
        "store_id",
        "store__code",
        "store__name",
        "store__country_code",
        "platform__platform_type",
    ).distinct().order_by("store__code")
    inventory = InventorySnapshot.objects.filter(
        tenant=request.user.tenant,
        source_run__sync_job__integration_config__platform="jifeng_wms",
        source_run__sync_job__resource_type="inventory_snapshot",
    ).select_related("warehouse")
    inventory = filter_inventory_queryset(request.user, permission_code, inventory)
    sync_jobs = filter_sync_job_queryset(
        request.user,
        permission_code,
        SyncJob.objects.filter(tenant=request.user.tenant),
    )
    return {
        "platforms": list(orders.values_list("platform__platform_type", flat=True).distinct().order_by("platform__platform_type")),
        "stores": [
            {
                "id": row["store_id"],
                "code": row["store__code"],
                "name": row["store__name"],
                "region": row["store__country_code"],
                "platform": row["platform__platform_type"],
            }
            for row in stores
        ],
        "sites": list(inventory.values_list("site_code", flat=True).distinct().order_by("site_code")),
        "warehouses": [
            {
                "id": row["warehouse_id"],
                "code": row["warehouse__code"],
                "name": row["warehouse__name"],
                "site": row["site_code"],
            }
            for row in inventory.values(
                "warehouse_id", "warehouse__code", "warehouse__name", "site_code"
            ).distinct().order_by("warehouse__code")
        ],
        "currencies": list(orders.values_list("currency", flat=True).distinct().order_by("currency")),
        "order_statuses": list(orders.values_list("normalized_status", flat=True).distinct().order_by("normalized_status")),
        "refund_statuses": list(
            _scoped_refunds(request, permission_code)
            .values_list("normalized_status", flat=True)
            .distinct()
            .order_by("normalized_status")
        ),
        "coverage_statuses": list(sync_jobs.values_list("status", flat=True).distinct().order_by("status")),
    }


def _summary_metrics(summaries):
    def money(key):
        return {
            row["currency"]: _decimal_string(row[key])
            for row in summaries
            if row["currency"]
        }

    return [
        {
            "code": "order_count",
            "label": "订单量",
            "value": sum(int(row["orders"] or 0) for row in summaries),
            "unit": "单",
            "change": f"取消 {sum(int(row['cancelled_orders'] or 0) for row in summaries)} 单",
        },
        {
            "code": "units_sold",
            "label": "销售件数",
            "value": sum(int(row["units"] or 0) for row in summaries),
            "unit": "件",
            "change": "按订单明细汇总",
        },
        {
            "code": "gross_sales",
            "label": "销售额",
            "money": money("gross"),
            "change": "按来源币种展示",
        },
        {
            "code": "net_sales",
            "label": "净销售额",
            "money": {
                row["currency"]: _decimal_string(
                    Decimal(row["gross"] or 0) - Decimal(row["refunds"] or 0)
                )
                for row in summaries
                if row["currency"]
            },
            "change": "扣除退款金额",
        },
    ]


def _sales_quality(orders, refunds, summaries):
    items = SalesOrderItem.objects.filter(sales_order__in=orders)
    refund_items = RefundReturnItem.objects.filter(refund_return__in=refunds)
    # The per-currency summary already counted all orders, including the empty
    # currency bucket; avoid a second unfiltered scan of the scoped order set.
    order_count = sum(int(row["orders"] or 0) for row in summaries)
    missing_currency_orders = sum(int(row["orders"] or 0) for row in summaries if row["currency"] == "")
    item_stats = items.aggregate(total=Count("pk"), problems=Count("pk", filter=Q(seller_sku="") | Q(internal_sku__isnull=True)), unmapped=Count("pk", filter=Q(internal_sku__isnull=True)))
    refund_stats = refunds.aggregate(total=Count("pk"), unlinked=Count("pk", filter=Q(sales_order__isnull=True)))
    refund_item_stats = refund_items.aggregate(total=Count("pk"), unmapped=Count("pk", filter=Q(internal_sku__isnull=True)))
    checked_rows = order_count + item_stats["total"] + refund_stats["total"] + refund_item_stats["total"]
    problem_rows = missing_currency_orders + item_stats["problems"] + refund_stats["unlinked"] + refund_item_stats["unmapped"]
    score = max(0, round((1 - problem_rows / checked_rows) * 100)) if checked_rows else 100
    refreshed_at = max((row["refreshed_at"] for row in summaries if row["refreshed_at"]), default=None)
    return {
        "score": score,
        "status": "healthy" if score >= 95 else "warning",
        "metric_version": "reports-v2",
        "refreshed_at": refreshed_at,
        "checked_rows": checked_rows,
        "problem_rows": problem_rows,
        "linkage": {
            "order_item_count": item_stats["total"], "unmapped_order_items": item_stats["unmapped"],
            "refund_count": refund_stats["total"], "unlinked_refunds": refund_stats["unlinked"],
            "refund_item_count": refund_item_stats["total"], "unmapped_refund_items": refund_item_stats["unmapped"],
        },
    }


def _sales_quality_projection(orders, refunds):
    """Compute the quality payload without building monetary/unit summaries."""
    item_stats = SalesOrderItem.objects.filter(sales_order__in=orders).aggregate(
        total=Count("pk"),
        problems=Count("pk", filter=Q(seller_sku="") | Q(internal_sku__isnull=True)),
        unmapped=Count("pk", filter=Q(internal_sku__isnull=True)),
    )
    refund_stats = refunds.aggregate(
        total=Count("pk"), unlinked=Count("pk", filter=Q(sales_order__isnull=True)),
        refreshed_at=Max("updated_at_utc", filter=Q(normalized_status="completed")),
    )
    refund_item_stats = RefundReturnItem.objects.filter(refund_return__in=refunds).aggregate(
        total=Count("pk"), unmapped=Count("pk", filter=Q(internal_sku__isnull=True)),
    )
    order_stats = orders.aggregate(
        total=Count("pk"), missing_currency=Count("pk", filter=Q(currency="")),
        refreshed_at=Max("updated_at_utc"),
    )
    checked_rows = order_stats["total"] + item_stats["total"] + refund_stats["total"] + refund_item_stats["total"]
    problem_rows = order_stats["missing_currency"] + item_stats["problems"] + refund_stats["unlinked"] + refund_item_stats["unmapped"]
    score = max(0, round((1 - problem_rows / checked_rows) * 100)) if checked_rows else 100
    refreshed_at = max(filter(None, (order_stats["refreshed_at"], refund_stats["refreshed_at"])), default=None)
    return {
        "score": score,
        "status": "healthy" if score >= 95 else "warning",
        "metric_version": "reports-v2",
        "refreshed_at": refreshed_at,
        "checked_rows": checked_rows,
        "problem_rows": problem_rows,
        "linkage": {
            "order_item_count": item_stats["total"], "unmapped_order_items": item_stats["unmapped"],
            "refund_count": refund_stats["total"], "unlinked_refunds": refund_stats["unlinked"],
            "refund_item_count": refund_item_stats["total"], "unmapped_refund_items": refund_item_stats["unmapped"],
        },
    }


def _sales_quality_not_evaluated(summaries=()):
    refreshed_at = max((row["refreshed_at"] for row in summaries if row.get("refreshed_at")), default=None)
    return {
        "score": None,
        "status": "not_evaluated",
        "metric_version": "reports-v2",
        "refreshed_at": refreshed_at,
        "checked_rows": None,
        "problem_rows": None,
        "linkage": {
            "order_item_count": None, "unmapped_order_items": None,
            "refund_count": None, "unlinked_refunds": None,
            "refund_item_count": None, "unmapped_refund_items": None,
        },
    }


def _sales_management_metrics(summaries, refund_count=0):
    order_count = sum(int(row["orders"] or 0) for row in summaries)
    gross = {
        row["currency"]: _decimal_string(row["gross"])
        for row in summaries
        if row["currency"]
    }
    refunds = {
        row["currency"]: _decimal_string(row["refunds"])
        for row in summaries
        if row["currency"]
    }
    gross_total = sum((Decimal(value) for value in gross.values()), ZERO)
    refund_total = sum((Decimal(value) for value in refunds.values()), ZERO)
    return [
        {
            "code": "gross_sales",
            "label": "销售额",
            "money": gross,
            "change": "按来源币种分别展示",
        },
        {
            "code": "net_sales",
            "label": "净销售额",
            "money": {
                row["currency"]: _decimal_string(
                    Decimal(row["gross"] or 0) - Decimal(row["refunds"] or 0)
                )
                for row in summaries
                if row["currency"]
            },
            "change": "销售额减退款金额",
        },
        {
            "code": "order_count",
            "label": "订单量",
            "value": order_count,
            "change": f"取消 {sum(int(row['cancelled_orders'] or 0) for row in summaries)} 单",
        },
        {
            "code": "units_sold",
            "label": "销量",
            "value": sum(int(row["units"] or 0) for row in summaries),
            "change": "按订单商品数量汇总",
        },
        {
            "code": "average_order_value",
            "label": "客单价",
            "money": {
                currency: _decimal_string(Decimal(amount) / order_count if order_count else 0)
                for currency, amount in gross.items()
            },
            "change": "销售额 ÷ 订单量",
        },
        {
            "code": "refund_rate",
            "label": "退款率",
            "value": f"{(refund_total / gross_total * 100 if gross_total else ZERO):.1f}%",
            "change": f"{refund_count} 个退款退货单",
        },
    ]


def _sales_page_context(orders, refunds, quality_projection=False):
    if quality_projection:
        quality = _sales_quality_projection(orders, refunds)
        return {
            "source_status": "ready" if quality["checked_rows"] else "pending",
            "refreshed_at": quality["refreshed_at"],
            "definition": {
                "currency_basis": "按来源币种分别展示",
                "data_scope": "当前租户、当前角色及授权门店",
            },
            "quality": quality,
            "summary_metrics": [],
        }
    summaries = _currency_summary(orders, refunds, original_dimensions=True)
    quality = _sales_quality(orders, refunds, summaries)
    order_count = sum(int(row["orders"] or 0) for row in summaries)
    refund_count = quality["linkage"]["refund_count"]
    return {
        "source_status": "ready" if order_count or refund_count else "pending",
        "refreshed_at": quality["refreshed_at"],
        "definition": {
            "currency_basis": "按来源币种分别展示",
            "data_scope": "当前租户、当前角色及授权门店",
        },
        "quality": quality,
        "summary_metrics": _sales_management_metrics(summaries, refund_count),
    }


def commerce_overview_payload(
    request,
    permission_code,
    dashboard_type="overview",
    original_dimensions=False,
    sales_management=False,
):
    orders = _scoped_orders(request, permission_code)
    refunds = _scoped_refunds(request, permission_code)
    summaries = _currency_summary(orders, refunds, original_dimensions=original_dimensions)
    evaluate_quality = request.query_params.get("include_quality") != "false"
    currency_groups = [
        {"currency": row["currency"], "metrics": _currency_metrics(row), "refreshed_at": row["refreshed_at"]}
        for row in summaries
    ]
    single = currency_groups[0] if len(currency_groups) == 1 else None
    if request.query_params.get("compact") == "true":
        return {
            "api_status": "connected", "dashboard_type": dashboard_type,
            "currency_groups": currency_groups,
            "quality": _sales_quality(orders, refunds, summaries) if evaluate_quality else _sales_quality_not_evaluated(summaries),
            "metrics": single["metrics"] if single else [], "results": [], "count": 0,
            "definition": {"metric_version": "reports-v2", "refund_basis": "仅 completed 状态计入退款扣减", "currency_basis": "按原币分别展示"},
        }
    store_rows = _store_rows(orders, refunds, original_dimensions=original_dimensions)
    daily = (
        business_daily_rows(orders, refunds)
        if dashboard_type == "overview" and not sales_management and original_dimensions
        else order_daily_rows(orders, refunds)
    )
    return {
        "api_status": "connected",
        "dashboard_type": dashboard_type,
        "source_status": "ready" if orders.exists() else "pending",
        "definition": {
            "currency_basis": "Amounts are grouped by currency and never directly combined.",
            "timezone_basis": "Store-local dates are converted to UTC half-open intervals.",
            "refund_basis": "Refund amounts come only from refund_return.",
        },
        "aggregation_status": "single_currency" if single else ("grouped_by_currency" if summaries else "empty"),
        "currency": single["currency"] if single else None,
        "metrics": single["metrics"] if single else [],
        "summary_metrics": (
            _sales_management_metrics(summaries, refunds.count())
            if sales_management
            else _summary_metrics(summaries)
        ),
        "quality": _sales_quality(orders, refunds, summaries) if evaluate_quality else _sales_quality_not_evaluated(summaries),
        "currency_groups": currency_groups,
        "trend": _analytics_trend_rows(orders, refunds, daily=daily) if original_dimensions else _trend_rows(orders, refunds, daily=daily),
        "results": store_rows[:50],
        "count": len(store_rows),
        "fact_count": orders.count(),
        **({"metric_daily": daily} if dashboard_type == "overview" and not sales_management and original_dimensions else {}),
        **({"order_daily": daily, "order_currency_groups": order_report_groups(daily)} if sales_management else {}),
    }


class SalesOverviewView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        data = commerce_overview_payload(
            request,
            self.read_permission_code,
            original_dimensions=True,
            sales_management=True,
        )
        return success_response(convert_sales_payload(request, data))


class DashboardMonthlySalesView(APIView):
    """Small, permission-scoped monthly gross sales projection for the dashboard."""

    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        today = timezone.localdate(timezone=ZoneInfo(settings.SUPPLY_CHAIN_TIME_ZONE))
        month_value = request.query_params.get("month")
        if month_value is not None:
            if len(request.query_params.getlist("month")) != 1 or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month_value):
                raise ValidationError({"month": "月份必须为 YYYY-MM 格式。"})
            try:
                month_start = date.fromisoformat(f"{month_value}-01")
            except ValueError as exc:
                raise ValidationError({"month": "月份无效。"}) from exc
            if month_start.year == 1:
                raise ValidationError({"month": "月份超出可查询范围。"})
            if month_start > today.replace(day=1):
                raise ValidationError({"month": "不能选择未来月份。"})
        else:
            month_start = today.replace(day=1)
        current_month = month_start == today.replace(day=1)
        through = today if current_month else (month_start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        previous_day = month_start - timedelta(days=1)
        from .dashboard_scope import dashboard_stores

        permission_cache = getattr(request, "_permission_resolution_cache", None)
        stores = list(dashboard_stores(request.user, self.read_permission_code, permission_cache).values(
            "id", "code", "name", "platform_store_name", "timezone", "currency", "country_code",
            "platform_id", "platform__name", "platform__code", "platform__platform_type",
        ))
        platforms = {store["platform_id"]: {"id": store["platform_id"],
            "name": store["platform__name"], "code": store["platform__code"]} for store in stores}
        platform_id = request.query_params.get("platform_id")
        if platform_id is not None:
            if (len(request.query_params.getlist("platform_id")) != 1 or not platform_id.isascii()
                    or not platform_id.isdecimal() or len(platform_id) > 19
                    or not 0 < int(platform_id) <= 9223372036854775807):
                raise ValidationError({"platform_id": "平台 ID 必须为有效的正整数。"})
            platform_id = int(platform_id)
            if platform_id not in platforms:
                raise PermissionDenied("当前账号无权查看该平台的数据。")
            stores = [store for store in stores if store["platform_id"] == platform_id]
        single = request.query_params.getlist("store_id")
        multiple = request.query_params.getlist("store_ids")
        if len(single) > 1 or len(multiple) > 1 or (single and multiple):
            raise ValidationError({"store_ids": "请提供一组店铺 ID。"})
        raw_ids = multiple[0].split(",", 250) if multiple else single
        if len(raw_ids) > 250 or any(
            not value.isascii() or not value.isdecimal() or len(value) > 19
            or not 0 < int(value) <= 9223372036854775807 for value in raw_ids
        ):
            raise ValidationError({"store_ids": "店铺 ID 必须为有效的正整数，最多选择 250 家。"})
        store_ids = list(dict.fromkeys(map(int, raw_ids)))
        selected_ids = set(store_ids)
        if not selected_ids.issubset({store["id"] for store in stores}):
            raise PermissionDenied("当前账号无权查看所选店铺的销售数据。")
        selected_stores = [store for store in stores if not selected_ids or store["id"] in selected_ids]
        scoped_orders = SalesOrder.objects.filter(tenant_id=request.user.tenant_id)
        scoped_orders = filter_sales_queryset(
            request.user, self.read_permission_code, scoped_orders, permission_cache=permission_cache,
        )

        # Options come from master data rather than scanning historical facts.
        # Each store's time range can use the tenant/store/created_at index.
        date_scope = Q(pk__in=[])
        stores_by_timezone = {}
        utc_ranges = []
        for store in selected_stores:
            try:
                zone = ZoneInfo(store["timezone"])
            except Exception as exc:
                raise ValidationError({"timezone": "Invalid store timezone."}) from exc
            start_utc = datetime.combine(previous_day, time.min, tzinfo=zone).astimezone(UTC)
            end_utc = datetime.combine(through + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
            stores_by_timezone.setdefault(store["timezone"], []).append(store["id"])
            utc_ranges.append((start_utc, end_utc))
        for zone_name, zone_store_ids in stores_by_timezone.items():
            zone = ZoneInfo(zone_name)
            start_utc = datetime.combine(previous_day, time.min, tzinfo=zone).astimezone(UTC)
            end_utc = datetime.combine(through + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
            date_scope |= Q(store_id__in=zone_store_ids, created_at_utc__gte=start_utc, created_at_utc__lt=end_utc)

        orders = scoped_orders.filter(date_scope).exclude(normalized_status="cancelled")
        item_totals = (
            SalesOrderItem.objects.filter(sales_order_id=OuterRef("pk"))
            .order_by()
            .values("sales_order_id")
            .annotate(total=Sum("quantity"))
            .values("total")[:1]
        )
        orders = orders.annotate(order_quantity=Coalesce(Subquery(item_totals, output_field=BigIntegerField()), 0))
        range_start = min((start for start, _ in utc_ranges), default=datetime(1970, 1, 1, tzinfo=UTC))
        range_end = max((end for _, end in utc_ranges), default=range_start + timedelta(microseconds=1))
        local_day = _local_day_expression(
            orders, "created_at_utc", "store__timezone", timezone_store_ids=stores_by_timezone,
            start=range_start, end=range_end,
        )
        grouped = (
            orders.order_by()
            .annotate(local_day=local_day)
            .values("local_day", "currency")
            .annotate(amount=Sum("order_total_amount"), quantity=Sum("order_quantity"))
        )
        currencies = {}
        # The bounded store/time index avoids scanning every order in the tenant.
        from apps.reports.query_hints import bounded_fact_projection
        from hashlib import sha256
        from django.core.cache import cache
        from django.core.exceptions import EmptyResultSet

        try:
            sql, params = grouped.query.get_compiler(using=grouped.db).as_sql()
        except EmptyResultSet:
            grouped = []
        else:
            fingerprint = sha256(repr((grouped.db, request.user.tenant_id, request.user.pk, sql, params)).encode()).hexdigest()
            cache_key = f"dashboard-monthly-sales:v1:{fingerprint}"
            cached = cache.get(cache_key)
            if cached is None:
                with bounded_fact_projection({
                    "dataset": "sales", "filters": {"date_from": previous_day, "date_to": through},
                }):
                    grouped = list(grouped)
                cache.set(cache_key, tuple(grouped), timeout=30)
            else:
                grouped = cached
        for row in grouped:
            currency = row["currency"] or ""
            if not currency:
                continue
            day = row["local_day"].isoformat()
            target = currencies.setdefault(currency, {"previous": {"amount": "0", "quantity": 0}, "daily": []})
            values = {"amount": _decimal_string(row["amount"]), "quantity": int(row["quantity"] or 0)}
            if day == previous_day.isoformat():
                target["previous"] = values
            elif month_start.isoformat() <= day <= through.isoformat():
                target["daily"].append({"date": day, **values})

        from .dashboard_advertising import dashboard_advertising
        advertising_status, advertising, ad_comparison = dashboard_advertising(
            request, selected_stores, previous_day, through, comparison=True,
        )
        for (currency, day), spend in advertising.items():
            if spend is None:
                continue
            target = currencies.setdefault(currency, {"previous": {"amount": "0", "quantity": 0}, "daily": []})
            if day == previous_day.isoformat():
                target["previous"]["ad_spend"] = _decimal_string(spend)
            else:
                row = next((item for item in target["daily"] if item["date"] == day), None)
                if row is None:
                    row = {"date": day, "amount": "0", "quantity": 0}
                    target["daily"].append(row)
                row["ad_spend"] = _decimal_string(spend)
        for values in currencies.values():
            values["previous"].setdefault("ad_spend", None)
            for row in values["daily"]:
                row.setdefault("ad_spend", None)
        for (currency, day), comparison_row in ad_comparison.items():
            target = currencies.get(currency)
            if comparison_row is None:
                if target:
                    row = next((item for item in target["daily"] if item["date"] == day), None)
                    if row is not None:
                        row["ad_comparison"] = None
                continue
            target = target or currencies.setdefault(currency, {"previous": {"amount": "0", "quantity": 0}, "daily": []})
            target["previous"].setdefault("ad_spend", None)
            row = next((item for item in target["daily"] if item["date"] == day), None)
            if row is None:
                row = {"date": day, "amount": "0", "quantity": 0, "ad_spend": None}
                target["daily"].append(row)
            row["ad_comparison"] = comparison_row

        from apps.masterdata.exchange_rates import tenant_cny_rates
        from .dashboard_cny import cny_summary
        cny_total = cny_summary(
            [{"currency": currency, "previous": values["previous"], "daily": values["daily"]}
             for currency, values in sorted(currencies.items())],
            tenant_cny_rates(request.user.tenant), selected_stores,
        )
        return success_response({
            "platforms": sorted(platforms.values(), key=lambda item: (item["name"], item["id"])),
            "selected_platform_id": platform_id,
            "advertising_status": advertising_status,
            "stores": [{key: store[key] for key in ("id", "code", "name", "platform_store_name")} for store in stores],
            "selected_store_id": store_ids[0] if len(store_ids) == 1 else None,
            "selected_store_ids": store_ids,
            "month": month_start.strftime("%Y-%m"),
            "through": through.isoformat(),
            "today": today.isoformat(),
            "previous_day": previous_day.isoformat(),
            "currencies": [
                {
                    "currency": currency,
                    "previous": values["previous"],
                    "daily": sorted(values["daily"], key=lambda item: item["date"]),
                }
                for currency, values in sorted(currencies.items())
                if (
                    values["daily"]
                    or Decimal(values["previous"]["amount"]) != 0
                    or values["previous"]["quantity"] != 0
                    or values["previous"].get("ad_spend") is not None
                )
            ],
            "cny_summary": cny_total,
        })


class SalesTrendView(SalesOverviewView):
    def get(self, request):
        orders = _scoped_orders(request, self.read_permission_code)
        refunds = _scoped_refunds(request, self.read_permission_code)
        rows = _trend_rows(orders, refunds)
        return success_response({"count": len(rows), "results": rows})



def filtered_order_records(request, queryset=None, *, ignore_status=False):
    if queryset is None:
        queryset = _scoped_orders(request, "sales_management.orders.view")
    scoped_orders = queryset
    tk_type = request.query_params.get("tk_order_type")
    if tk_type:
        from apps.influencers.models import AffiliateOrderSnapshot, SampleFulfillment
        queryset = queryset.filter(platform__platform_type="tiktok").exclude(external_order_id="")
        if tk_type == "sample":
            samples = SampleFulfillment.objects.filter(tenant_id=request.user.tenant_id,
                store_id=OuterRef("store_id"), sample_order_no=OuterRef("external_order_id"), is_deleted=False)
            queryset = queryset.filter(Q(source_details__tk_sample_kind__in=["free", "refundable"]) | Exists(samples))
        elif tk_type == "affiliate":
            matches = AffiliateOrderSnapshot.objects.filter(tenant_id=request.user.tenant_id,
                store_id=OuterRef("store_id"), order_id=OuterRef("external_order_id"))
            queryset = queryset.filter(Exists(matches))
        else:
            raise ValidationError({"tk_order_type": "无效的订单类型"})
    internal_sku_id = request.query_params.get("internal_sku_id")
    if internal_sku_id is not None:
        if (len(request.query_params.getlist("internal_sku_id")) != 1
                or not internal_sku_id.isascii() or not internal_sku_id.isdecimal()
                or len(internal_sku_id) > 19 or not 0 < int(internal_sku_id) <= 9223372036854775807):
            raise ValidationError({"internal_sku_id": "系统SKU ID必须为有效的正整数。"})
        # Resolve canonical identity only inside the caller's authorized order set.
        items = SalesOrderItem.objects.filter(
            sales_order__in=scoped_orders, internal_sku_id=int(internal_sku_id),
            internal_sku__tenant_id=request.user.tenant_id,
        )
        queryset = queryset.filter(pk__in=Subquery(items.values("sales_order_id")))
    if _parse_boolean(request.query_params.get("exclude_cancelled"), "exclude_cancelled"):
        queryset = queryset.exclude(normalized_status="cancelled")
    if _parse_boolean(request.query_params.get("unmapped_only"), "unmapped_only"):
        queryset = queryset.filter(pk__in=Subquery(scoped_orders.filter(items__internal_sku__isnull=True).values("pk")))
    order_id = request.query_params.get("external_order_id") or request.query_params.get("order_no")
    if order_id:
        lookup = "external_order_id" if _parse_boolean(request.query_params.get("order_exact"), "order_exact") else "external_order_id__icontains"
        queryset = queryset.filter(**{lookup: order_id})
    if request.query_params.get("sku") or request.query_params.get("source_sku"):
        value = request.query_params.get("sku", "")
        lookup = "" if _parse_boolean(request.query_params.get("sku_exact"), "sku_exact") else "__icontains"
        if request.query_params.get("sku_mode") or request.query_params.get("source_sku"):
            items = filter_sku_codes(SalesOrderItem.objects.filter(sales_order__in=scoped_orders), tenant_id=request.user.tenant_id, code=value, mode=request.query_params.get("sku_mode", ""), store_field="sales_order__store_id", mapping_as_of=request.query_params.get("mapping_as_of", ""))
            if request.query_params.get("source_sku"):
                items = filter_sku_codes(items, tenant_id=request.user.tenant_id, code=request.query_params["source_sku"], mode="source")
            matched = scoped_orders.filter(pk__in=Subquery(items.values("sales_order_id")))
        else:
            matched = scoped_orders.filter(Q(**{"items__seller_sku"+lookup: value}) | Q(**{"items__internal_sku__sku_code"+lookup: value}))
        queryset = queryset.filter(pk__in=Subquery(matched.values("pk")))
    has_refund = _parse_boolean(request.query_params.get("has_refund_return"), "has_refund_return")
    if has_refund is not None:
        refund_exists = _order_linked_refunds(request.user.tenant_id).filter(sales_order_id=OuterRef("pk"))
        queryset = queryset.filter(Exists(refund_exists) if has_refund else ~Exists(refund_exists))
    if request.query_params.get("refund_status"):
        matching_refund = _order_linked_refunds(request.user.tenant_id).filter(
            sales_order_id=OuterRef("pk"),
            normalized_status=request.query_params["refund_status"],
        )
        queryset = queryset.filter(Exists(matching_refund))
    if request.query_params.get("reminder_id"):
        from apps.integrations.feishu_reminders import apply_reminder_scope
        queryset = apply_reminder_scope(request, queryset, "orders")
    from .order_workspace_filters import filter_workspace
    queryset = filter_workspace(request, queryset)
    status_values = (request.query_params.getlist("order_statuses") or
                     request.query_params.getlist("status") or request.query_params.getlist("order_status"))
    statuses = list(dict.fromkeys(value.strip() for values in status_values
                                 for value in values.split(',') if value.strip()))
    if len(statuses) > 30:
        raise ValidationError({'status': '订单状态最多选择 30 项。'})
    if statuses and not ignore_status:
        if request.query_params.get('unified_status') == 'true':
            from .order_status import ORDER_STATES, filter_order_state
            if any(value not in ORDER_STATES for value in statuses):
                raise ValidationError({'status': '无效的统一订单状态。'})
            queryset = filter_order_state(queryset, statuses)
        else:
            queryset = queryset.filter(normalized_status__in=statuses)
    return queryset


def filtered_refund_records(request, queryset=None):
    if queryset is None:
        queryset = _scoped_refunds(request, "sales_management.returns.view")
    scoped_refunds = queryset
    if _parse_boolean(request.query_params.get("unmapped_only"), "unmapped_only"):
        queryset = queryset.filter(pk__in=Subquery(scoped_refunds.filter(items__internal_sku__isnull=True).values("pk")))
    if request.query_params.get("refund_status") or request.query_params.get("status"):
        queryset = queryset.filter(normalized_status=request.query_params.get("refund_status") or request.query_params["status"])
    if request.query_params.get("case_type") or request.query_params.get("return_type"):
        queryset = queryset.filter(case_type=request.query_params.get("case_type") or request.query_params["return_type"])
    if request.query_params.get("sku") or request.query_params.get("source_sku"):
        lookup = "" if _parse_boolean(request.query_params.get("sku_exact"), "sku_exact") else "__icontains"
        value = request.query_params.get("sku", "")
        if request.query_params.get("sku_mode") or request.query_params.get("source_sku"):
            items = filter_sku_codes(RefundReturnItem.objects.filter(refund_return__in=scoped_refunds), tenant_id=request.user.tenant_id, code=value, mode=request.query_params.get("sku_mode", ""), store_field="refund_return__store_id", mapping_as_of=request.query_params.get("mapping_as_of", ""))
            if request.query_params.get("source_sku"):
                items = filter_sku_codes(items, tenant_id=request.user.tenant_id, code=request.query_params["source_sku"], mode="source")
            matched = scoped_refunds.filter(pk__in=Subquery(items.values("refund_return_id")))
        else:
            matched = scoped_refunds.filter(Q(**{"items__seller_sku"+lookup: value}) | Q(**{"items__internal_sku__sku_code"+lookup: value}))
        queryset = queryset.filter(pk__in=Subquery(matched.values("pk")))
    if request.query_params.get("external_order_id"):
        lookup = "sales_order__external_order_id" if _parse_boolean(request.query_params.get("order_exact"), "order_exact") else "sales_order__external_order_id__icontains"
        queryset = queryset.filter(**{lookup: request.query_params["external_order_id"]})
    if request.query_params.get("reminder_id"):
        from apps.integrations.feishu_reminders import apply_reminder_scope
        queryset = apply_reminder_scope(request, queryset, "returns")
    return queryset.distinct()


class SalesOrderCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.orders.view"

    def get(self, request):
        scoped_orders = _scoped_order_facts(request, self.read_permission_code)
        if request.query_params.get('unified_status') == 'true':
            from .order_status import annotate_order_states
            scoped_orders = annotate_order_states(scoped_orders)
        summary_mode = request.query_params.get("workspace_summary", "true")
        if summary_mode not in {"true", "false", "only"}:
            raise ValidationError({"workspace_summary": "无效的汇总读取方式。"})
        if summary_mode == "only":
            from .order_workspace_filters import workspace_summary
            return success_response({"workspace_summary": workspace_summary(
                request, filtered_order_records(request, scoped_orders, ignore_status=True))})
        scoped_refunds = _scoped_refunds(request, self.read_permission_code)
        item_totals = (
            SalesOrderItem.objects.filter(sales_order_id=OuterRef("pk"))
            .order_by().values("sales_order_id")
            .annotate(quantity_sum=Sum("quantity"), line_total=Count("pk"))
        )
        # Pagination counts only matching orders; item totals are read for the
        # selected page instead of joining every order line before counting.
        queryset = scoped_orders.annotate(
            item_count=Coalesce(Subquery(item_totals.values("quantity_sum")[:1]), 0, output_field=BigIntegerField()),
            line_count=Coalesce(Subquery(item_totals.values("line_total")[:1]), 0, output_field=BigIntegerField()),
        )
        selection = filtered_order_records(request, scoped_orders)
        page, page_size = _pagination(request)
        sort_fields = {
            "platform": "platform__platform_type", "store.name": "store__name",
            "store.region": "store__country_code", "external_order_id": "external_order_id",
            "raw_status": "raw_status", "normalized_status": "normalized_status",
            "created_at_utc": "created_at_utc", "currency": "currency",
            "order_total_amount": "order_total_amount", "item_count": "item_count",
        }
        ordering = request.query_params.get("ordering", "")
        order_fields = ("-created_at_utc", "-id")
        if ordering:
            field = ordering.removeprefix("-")
            if field not in sort_fields:
                raise ValidationError({"ordering": "请选择销售订单中支持排序的列。"})
            order_fields = (("-" if ordering.startswith("-") else "") + sort_fields[field], "-id")
        if ordering.removeprefix("-") == "item_count":
            selection = selection.annotate(item_count=Coalesce(
                Subquery(item_totals.values("quantity_sum")[:1]), 0, output_field=BigIntegerField()))
        selection = selection.order_by(*order_fields)
        queryset = queryset.select_related(
            "platform", "store", "authorization", "internal_sync_batch__source",
        ).prefetch_related(
            Prefetch("refund_returns", queryset=_order_linked_refunds(request.user.tenant_id))
        ).order_by(*order_fields)
        workspace = request.query_params.get('presentation') == 'workspace'
        if workspace:
            queryset = queryset.prefetch_related(Prefetch('items', queryset=_sales_item_images(
                SalesOrderItem.objects.select_related('internal_spu', 'internal_sku'), 'sales_order')))
        def serialize_page(page_orders, **kwargs):
            # Resolve only this page's authorized IDs before any presentation joins.
            ids = list(page_orders.values_list("pk", flat=True))
            serializer = SalesOrderWorkspaceSerializer if workspace else SalesOrderSerializer
            # A matching order can change after page IDs are selected. Reapply
            # the request filters so stale IDs cannot leak into the response.
            current_page = filtered_order_records(request, queryset.filter(pk__in=ids))
            return serializer(current_page, **kwargs)

        total_count = None
        if (request.query_params.get('unified_status') == 'true'
                and (request.query_params.get('order_statuses') or request.query_params.get('status') or request.query_params.get('order_status')) == 'completed'
                and not request.query_params.get('search', '').strip()):
            from .order_status import unified_state_counts
            counts = unified_state_counts(filtered_order_records(request, scoped_orders, ignore_status=True))
            total_count = next((row['count'] for row in counts if row['normalized_status'] == 'completed'), 0)
        data = paginated_data(request, selection, serialize_page,
                              page=page, page_size=page_size, total_count=total_count)
        if workspace:
            from .order_workspace_filters import workspace_summary
            if summary_mode == 'true':
                data['workspace_summary'] = workspace_summary(request, filtered_order_records(request, scoped_orders, ignore_status=True))
            else:
                from .order_workspace_filters import visible_authorizations
                data['workspace_warehouses'] = list({auth.warehouse_id: {
                    'value': auth.warehouse_id, 'label': f'{auth.warehouse.code} · {auth.warehouse.name}',
                } for auth in visible_authorizations(request.user)}.values())
            from .order_warehouse_summary import attach_warehouse_summaries
            attach_warehouse_summaries(request.user, data['results'])
            from .order_presentation import attach_event_milestones
            attach_event_milestones(request.user.tenant_id, data['results'])
        if not request.query_params.get("reminder_id") and request.query_params.get("include_summary", "true").lower() != "false":
            data.update(_sales_page_context(scoped_orders, scoped_refunds))
        else:
            data.update(api_status="connected", source_status="ready" if data["count"] else "pending", definition={"metric_version": "reports-v2", "currency_basis": "来源币种"})
        return success_response(convert_sales_payload(request, data))


class SalesOrderDetailView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.orders.view"

    def get(self, request, pk):
        queryset = (
            _scoped_orders(request, self.read_permission_code)
            .annotate(
                item_count=Coalesce(Sum("items__quantity"), 0),
                line_count=Count("items", distinct=True),
            )
            .prefetch_related(
                Prefetch("items", queryset=_sales_item_images(SalesOrderItem.objects.select_related("internal_spu", "internal_sku"), "sales_order")),
                Prefetch(
                    "refund_returns",
                    queryset=_order_linked_refunds(request.user.tenant_id)
                    .select_related("platform", "store", "sales_order")
                    .prefetch_related(Prefetch("items", queryset=_sales_item_images(RefundReturnItem.objects.select_related("internal_sku", "sales_order_item"), "refund_return"))),
                ),
            )
        )
        if request.query_params.get('unified_status') == 'true':
            from .order_status import annotate_order_states
            queryset = annotate_order_states(queryset)
        order = get_object_or_404(queryset, pk=pk)
        data = SalesOrderDetailSerializer(order).data
        from .order_warehouse_summary import attach_warehouse_summaries
        attach_warehouse_summaries(request.user, [data])
        from .order_presentation import attach_event_milestones
        attach_event_milestones(request.user.tenant_id, [data])
        return success_response(convert_sales_payload(request, data))


class SalesReturnCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    # Refund/return records are exposed through the dedicated menu contract.
    # Keep order permissions scoped to order endpoints only.
    read_permission_code = "sales_management.returns.view"

    def get(self, request):
        scoped_orders = _scoped_orders(request, self.read_permission_code)
        scoped_refunds = _scoped_refunds(request, self.read_permission_code)
        queryset = scoped_refunds
        queryset = filtered_refund_records(request, queryset)
        page, page_size = _pagination(request)
        queryset = queryset.distinct().prefetch_related(Prefetch("items", queryset=_sales_item_images(RefundReturnItem.objects.select_related("internal_sku", "sales_order_item"), "refund_return")))
        data = paginated_data(request, queryset, SalesReturnSerializer, page=page, page_size=page_size)
        if not request.query_params.get("reminder_id") and request.query_params.get("include_summary", "true").lower() != "false":
            data.update(_sales_page_context(scoped_orders, scoped_refunds))
        else:
            data.update(api_status="connected", source_status="ready" if data["count"] else "pending", definition={"metric_version": "reports-v2", "refund_basis": "申请状态与已完成退款分列"})
        return success_response(convert_sales_payload(request, data))


class StoreSalesCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.stores.view"

    def get(self, request):
        orders = _scoped_orders(request, self.read_permission_code)
        refunds = _scoped_refunds(request, self.read_permission_code)
        rows = _store_rows(orders, refunds, original_dimensions=True)
        numeric_fields = {"gross_sales", "net_sales", "refund_amount", "order_count", "valid_order_count",
                          "cancelled_order_count", "cancelled_amount", "refund_case_count", "units_sold",
                          "average_order_value", "refund_rate"}
        ordering = request.query_params.get("ordering", "")
        if ordering:
            field = ordering.removeprefix("-")
            if field not in numeric_fields | {"store_name", "store_code", "platform", "region", "currency", "source_updated_at"}:
                raise ValidationError({"ordering": "Unsupported store report ordering."})
            present = [row for row in rows if row.get(field) is not None]
            present.sort(key=lambda row: Decimal(str(row[field])) if field in numeric_fields else str(row[field]),
                         reverse=ordering.startswith("-"))
            rows = present + [row for row in rows if row.get(field) is None]
        data = _paginated_rows(request, rows)
        data.update(_sales_page_context(orders, refunds))
        groups = []
        for currency in sorted({row["currency"] for row in rows}):
            selected = [row for row in rows if row["currency"] == currency]
            metrics = []
            for code, label, unit, definition in (
                ("order_count", "订单总量", "orders", "包含取消订单，按订单去重"),
                ("valid_order_count", "非取消订单数", "orders", "不含已取消订单"),
                ("gross_sales", "非取消订单销售额", currency, "非取消订单的订单总金额"),
                ("net_sales", "净销售额", currency, "非取消订单销售额减已完成退款金额"),
                ("units_sold", "非取消商品销量", "units", "非取消订单商品行数量，不包含取消订单商品"),
                ("refund_amount", "已完成退款金额", currency, "仅统计已完成状态的退款金额；未完成申请不扣减销售额"),
                ("refund_case_count", "退款售后单数", "orders", "所有状态的退款事实单据数，不等同于去重订单数；金额只统计已完成退款"),
                ("cancelled_order_count", "取消订单数", "orders", "已取消状态订单数"),
                ("cancelled_amount", "取消订单金额", currency, "取消订单总金额，不视作退款"),
            ):
                metrics.append({"code": code, "label": label, "unit": unit, "definition": definition,
                                "value": _decimal_string(sum((Decimal(str(row.get(code) or 0)) for row in selected), ZERO))})
            groups.append({"currency": currency, "metrics": metrics})
        data["currency_groups"] = groups
        daily = business_daily_rows(orders, refunds)
        data["trend"] = _analytics_trend_rows(orders, refunds, daily=daily)
        data["metric_daily"] = daily
        return success_response(convert_sales_payload(request, data))


class SKUSalesCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.skus.view"

    def get(self, request):
        orders = _scoped_orders(request, self.read_permission_code)
        refunds = _scoped_refunds(request, self.read_permission_code)
        if request.query_params.get("report") == "true" or request.query_params.get("sku_mode"):
            rows, groups, trend = sku_report(orders, refunds, request.query_params.get("grouping", "store"), request.query_params.get("sku", ""), request.query_params.get("sku_mode", ""), request.query_params.get("mapping_as_of", ""))
            ordering = request.query_params.get("ordering", "-gross_sales")
            field = ordering.removeprefix("-")
            numeric = {"gross_sales", "total_sales", "net_sales", "refund_amount", "refund_units", "units_sold", "total_units", "order_count", "valid_order_count", "cancelled_amount", "cancelled_units", "cancelled_order_count", "average_price"}
            if field not in numeric | {"sku", "seller_sku", "store_name", "currency"}:
                raise ValidationError({"ordering": "Unsupported SKU report ordering."})
            present = [row for row in rows if row.get(field) is not None]
            present.sort(key=lambda row: row[field], reverse=ordering.startswith("-"))
            data = _paginated_rows(request, present + [row for row in rows if row.get(field) is None])
            data.update(_sales_page_context(orders, refunds))
            data.update(currency_groups=groups, trend=trend)
            return success_response(convert_sales_payload(request, data))
        rows = _sku_rows(orders, refunds, original_dimensions=True)
        for field in ("sku", "spu"):
            if request.query_params.get(field):
                value = request.query_params[field].lower()
                rows = [row for row in rows if value in str(row[field]).lower()
                        or (field == "sku" and value in str(row["seller_sku"]).lower())]
        data = _paginated_rows(request, rows)
        data.update(_sales_page_context(orders, refunds))
        return success_response(convert_sales_payload(request, data))


class InventoryCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        return success_response(commerce_inventory_payload(request, self.read_permission_code))


class InventoryWorkbenchView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.view"

    def get(self, request):
        return success_response(inventory_workbench_payload(request, self.read_permission_code))


def _inventory_source(request, permission_code):
    return filter_inventory_queryset(
        request.user, permission_code,
        InventorySnapshot.objects.filter(
            tenant=request.user.tenant,
            source_run__tenant=request.user.tenant,
            source_run__sync_job__integration_config__platform="jifeng_wms",
            source_run__sync_job__resource_type="inventory_snapshot",
        ),
        getattr(request, "_permission_resolution_cache", None),
    ).order_by()


def _inventory_latest(source, *, daily=False):
    """Materialize an uncorrelated ranked identity set once per SQL statement.

    Aliyun's 325k-row table regressed to 300s with a dependent LIMIT subquery.
    Keep all row-sensitive filters outside this identity selection.
    """
    if not daily:
        from .inventory_queries import materialized_latest_inventory
        return materialized_latest_inventory(source, prefer_inventory_cover(source))
    partition = [F("site_code"), F("warehouse_id"), F("source_sku")]
    ranked = prefer_inventory_cover(source).order_by()
    if daily:
        ranked = ranked.annotate(snapshot_day=TruncDate("snapshot_at_utc", tzinfo=UTC))
        partition.append(F("snapshot_day"))
    ids = ranked.annotate(snapshot_rank=Window(
        expression=RowNumber(), partition_by=partition,
        order_by=[F("snapshot_at_utc").desc(), F("pk").desc()],
    )).filter(snapshot_rank=1).values("pk")
    return source.filter(pk__in=Subquery(ids))


def inventory_workbench_payload(request, permission_code):
    risk = request.query_params.get("risk", "")
    sales_report = request.query_params.get("sales_report") == "true"
    summary_only = sales_report and request.query_params.get("summary_only") == "true"
    sales_categories = ("stock_no_sales", "sales_no_stock", "sales_unknown")
    allowed_risks = sales_categories if sales_report else ("out", "low", "locked", "unmapped")
    if risk and risk not in allowed_risks:
        raise ValidationError({"risk": "请选择有效的库存销量分类。" if sales_report else "请选择缺货、低库存、锁定偏高或未关联商品。"})
    include_virtual = str(request.query_params.get("include_virtual", "false")).lower()
    if include_virtual not in ("true", "false"):
        raise ValidationError({"include_virtual": "请选择是否包含虚拟商品。"})
    perspective = request.query_params.get("perspective", "operations")
    if perspective not in ("operations", "product", "manager"):
        raise ValidationError({"perspective": "请选择库存运营、商品运营或库存主管视角。"})
    warehouse_id = request.query_params.get("warehouse_id")
    if warehouse_id is not None:
        try:
            warehouse_id = int(warehouse_id)
            if warehouse_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError({"warehouse_id": "仓库 ID 必须为正整数。"}) from None
    focus_limit, focus_offset = 50, 0
    if sales_report:
        try:
            focus_offset = int(request.query_params.get("offset", 0))
            focus_limit = int(request.query_params.get("limit", 50))
            if focus_offset < 0 or not 1 <= focus_limit <= 100:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError({"pagination": "每页须为 1–100 条，偏移量须为非负整数。"}) from None
    sku = request.query_params.get("sku")
    if sku is not None:
        sku = sku.strip()
        if len(sku) > 100 or "\x00" in sku:
            raise ValidationError({"sku": "SKU 关键词不能超过 100 个字符，且不能包含空字符。"})

    source = _inventory_source(request, permission_code)
    sku_mode = request.query_params.get("sku_mode", "")
    mapping_as_of = request.query_params.get("mapping_as_of", "")
    validate_sku_mode(sku_mode, mapping_as_of)
    if sku_mode and sku:
        if warehouse_id is not None:
            source = source.filter(warehouse_id=warehouse_id)
        source = filter_sku_codes(source, tenant_id=request.user.tenant_id, code=sku, mode=sku_mode, source_field="source_sku", warehouse_field="warehouse_id", mapping_as_of=mapping_as_of)
    current_source = source
    if settings.INVENTORY_COMPLETE_BATCH_READS_ENABLED:
        from .inventory_batches import published_inventory_filter

        current_source = source.filter(published_inventory_filter(request.user.tenant_id))
    latest = _inventory_latest(current_source)
    if sku_mode == "related" and sku:
        latest = latest_identity_inventory(latest, evidence_queryset=source)
    if include_virtual == "false":
        latest = latest.exclude(internal_sku__inventory_type="virtual")

    report_source = latest
    if sales_report:
        if warehouse_id is not None:
            report_source = report_source.filter(warehouse_id=warehouse_id)
        if sku and not sku_mode:
            report_source = report_source.filter(
                Q(source_sku__icontains=sku) | Q(internal_sku__sku_code__icontains=sku)
            )

    out = Q(available_qty__lte=0)
    stock_no_sales = Q(pk__in=[])
    sales_no_stock = Q(pk__in=[])
    known_sales = Q(pk__in=[])
    sales_units = {}
    unlisted_by_country = {}
    if sales_report or request.query_params.get("exclude_zero_without_sales") == "true":
        from types import SimpleNamespace

        from apps.commerce.country_decisions import sales_windows

        zero_candidates = latest.filter(available_qty=0, on_hand_qty=0, internal_sku_id__isnull=False)
        if sales_report:
            zero_candidates = report_source.filter(
                Q(on_hand_qty__gt=0) | Q(available_qty__lte=0), internal_sku_id__isnull=False,
            )
        sku_ids_by_country = {}
        for country_code, sku_id in zero_candidates.order_by().values_list(
                "site_code", "internal_sku_id").distinct():
            if country_code:
                sku_ids_by_country.setdefault(country_code, set()).add(sku_id)
        for country_code, sku_ids in sku_ids_by_country.items():
            window = sales_windows(request.user, SimpleNamespace(country_code=country_code),
                                   sku_ids, (30,), inventory_only=True)[30]
            active_stores = StoreMaster.objects.filter(
                tenant_id=request.user.tenant_id, country_code__iexact=country_code, status="active",
            ).count()
            with_sales = [sku_id for sku_id in sku_ids if window["units_by_sku"].get(sku_id, 0) > 0]
            if sales_report:
                sales_units[country_code] = window["units_by_sku"]
                sold = Q(site_code=country_code, internal_sku_id__in=with_sales)
                sales_no_stock |= sold & Q(available_qty__lte=0)
                known_sales |= sold
            if sales_report:
                from apps.commerce.inventory_listing import linked_sku_ids
                linked = linked_sku_ids(request.user.tenant_id, country_code, sku_ids)
                unlisted_by_country[country_code] = set(sku_ids) - linked
                unlisted = unlisted_by_country[country_code] - set(with_sales)
                stock_no_sales |= Q(site_code=country_code, internal_sku_id__in=unlisted, on_hand_qty__gt=0)
                known_sales |= Q(site_code=country_code, internal_sku_id__in=unlisted, on_hand_qty__gt=0)
            if (not window["coverage_complete"] or window["unmapped"]
                    or window["bundle_composition_unverified"] or len(window["stores"]) != active_stores):
                continue
            without_sales = [sku_id for sku_id in sku_ids if not window["units_by_sku"].get(sku_id)]
            if sales_report:
                known_sales |= Q(site_code=country_code, internal_sku_id__in=sku_ids)
                stock_no_sales |= Q(site_code=country_code, internal_sku_id__in=without_sales, on_hand_qty__gt=0)
            out &= ~Q(site_code=country_code, internal_sku_id__in=without_sales,
                      available_qty=0, on_hand_qty=0)

    categories = {
        "stock_no_sales": stock_no_sales,
        "sales_no_stock": sales_no_stock,
        "sales_unknown": ~known_sales & (Q(on_hand_qty__gt=0) | Q(available_qty__lte=0)),
    }
    low = Q(available_qty__gt=0, available_qty__lte=5, reserved_qty__lte=F("available_qty"))
    locked = Q(available_qty__gt=0, reserved_qty__gt=F("available_qty"))
    healthy = Q(available_qty__gt=5, reserved_qty__lte=F("available_qty"))
    warehouse_rows = list(latest.values("warehouse_id", "warehouse__name", "warehouse__code").annotate(
        total=Coalesce(Sum("on_hand_qty"), 0),
        available=Coalesce(Sum("available_qty"), 0),
        reserved=Coalesce(Sum("reserved_qty"), 0),
        in_transit=Coalesce(Sum("in_transit_qty"), 0),
        sku_count=Count("pk"),
        out=Count("pk", filter=out),
        low=Count("pk", filter=low),
        locked=Count("pk", filter=locked),
        healthy=Count("pk", filter=healthy),
        mapped=Count("pk", filter=Q(internal_sku__isnull=False)),
        manager=Count("pk", filter=out | low | locked | Q(internal_sku__isnull=True)),
        at_risk=Count("pk", filter=out | low | locked),
        unmapped=Count("pk", filter=Q(internal_sku__isnull=True)),
        refreshed_at=Max("snapshot_at_utc"),
    ).order_by("warehouse__code", "warehouse_id"))
    aggregate = {key: sum(row[key] for row in warehouse_rows) for key in (
        "sku_count", "available", "reserved", "in_transit", "out", "low", "locked", "healthy", "mapped", "manager",
    )}
    aggregate["on_hand"] = sum(row["total"] for row in warehouse_rows)
    refreshed_at = max((row["refreshed_at"] for row in warehouse_rows), default=None)
    age_hours = max(0, round((timezone.now() - refreshed_at).total_seconds() / 3600, 1)) if refreshed_at else None
    freshness_status = "pending" if age_hours is None else ("fresh" if age_hours <= 24 else ("delayed" if age_hours <= 72 else "stale"))
    warehouses = [
        {
            "warehouse_id": row["warehouse_id"],
            "warehouse_name": row["warehouse__name"],
            "warehouse_code": row["warehouse__code"],
            "total": row["total"],
            "available": row["available"],
            "reserved": row["reserved"],
            "at_risk": row["at_risk"],
            "unmapped": row["unmapped"],
            "refreshed_at": row["refreshed_at"],
        }
        for row in warehouse_rows
    ]

    # One scoped pass retains sparse UTC observation days without 14 rescans.
    observed_days = [] if sales_report else list(prefer_inventory_cover(source).order_by().annotate(
        snapshot_day=TruncDate("snapshot_at_utc", tzinfo=UTC),
    ).values_list("snapshot_day", flat=True).distinct().order_by("-snapshot_day")[:14])
    daily_rows = []
    if observed_days:
        # Bound the daily calculation before selecting each SKU's final row.
        # Sparse histories still retain the last 14 observed UTC days.
        daily_source = source.filter(
            snapshot_at_utc__gte=datetime.combine(observed_days[-1], time.min, tzinfo=UTC)
        )
        daily = _inventory_latest(daily_source, daily=True).annotate(date=TruncDate("snapshot_at_utc", tzinfo=UTC))
        if sku_mode == "related" and sku:
            daily = latest_identity_inventory(daily, daily=True, evidence_queryset=daily_source)
        if include_virtual == "false":
            daily = daily.exclude(internal_sku__inventory_type="virtual")
        daily_rows = list(daily.values("date").annotate(
            total=Coalesce(Sum("on_hand_qty"), 0),
            available=Coalesce(Sum("available_qty"), 0),
            reserved=Coalesce(Sum("reserved_qty"), 0),
        ).order_by("-date")[:14])
    trend = [
        {"date": row["date"].isoformat(), "total": row["total"], "available": row["available"], "reserved": row["reserved"]}
        for row in reversed(daily_rows)
    ]

    category_counts = {}
    if sales_report:
        category_counts = report_source.aggregate(**{key: Count("pk", filter=value) for key, value in categories.items()})
        focus_source = report_source.filter(categories[risk] if risk else stock_no_sales | sales_no_stock)
    elif risk:
        focus_source = latest.filter({"out": out, "low": low, "locked": locked, "unmapped": Q(internal_sku__isnull=True)}[risk])
    elif perspective == "operations":
        focus_source = latest.filter(out | low | locked)
    elif perspective == "product":
        focus_source = latest.filter(internal_sku__isnull=True)
    else:
        focus_source = latest.filter(out | low | locked | Q(internal_sku__isnull=True))
    if warehouse_id is not None:
        focus_source = focus_source.filter(warehouse_id=warehouse_id)
    if sku and not sku_mode:
        focus_source = focus_source.filter(Q(source_sku__icontains=sku) | Q(internal_sku__sku_code__icontains=sku))
    if sales_report:
        focus_total = category_counts[risk] if risk else category_counts["stock_no_sales"] + category_counts["sales_no_stock"]
    elif warehouse_id is not None or sku:
        focus_total = focus_source.count()
    elif risk:
        focus_total = aggregate["sku_count"] - aggregate["mapped"] if risk == "unmapped" else aggregate[risk]
    elif perspective == "operations":
        focus_total = aggregate["out"] + aggregate["low"] + aggregate["locked"]
    elif perspective == "product":
        focus_total = aggregate["sku_count"] - aggregate["mapped"]
    else:
        focus_total = aggregate["manager"]
    focus_rows = [] if summary_only else focus_source.select_related("warehouse", "internal_sku", "internal_sku__spu").annotate(
        risk_rank=Case(
            When(out, then=Value(0)),
            When(low, then=Value(1)),
            When(locked, then=Value(2)),
            default=Value(3),
        )
    ).order_by("risk_rank", "-snapshot_at_utc", "pk")[focus_offset:focus_offset + focus_limit]
    focus = []
    for row in focus_rows:
        row_risk = "out" if row.available_qty <= 0 else (
            "low" if row.available_qty <= 5 and row.reserved_qty <= row.available_qty else (
                "locked" if row.reserved_qty > row.available_qty else "healthy"
            )
        )
        if sales_report:
            row_risk = (
                "sales_unknown" if risk == "sales_unknown"
                else "sales_no_stock" if sales_units.get(row.site_code, {}).get(row.internal_sku_id, 0) > 0
                else "stock_no_sales"
            )
        focus.append({
            "warehouse_id": row.warehouse_id,
            "warehouse_name": row.warehouse.name,
            "source_sku": row.source_sku,
            "internal_sku": row.internal_sku.sku_code if row.internal_sku_id else None,
            "product_name": (row.internal_sku.product_name or row.internal_sku.spu.product_name or "") if row.internal_sku_id else "",
            "color_code": row.internal_sku.color_code or "" if row.internal_sku_id else "",
            "specification": row.internal_sku.specification or "" if row.internal_sku_id else "",
            **({
                "on_hand_qty": row.on_hand_qty,
                "platform_mapping_status": "unlinked" if row.internal_sku_id in unlisted_by_country.get(row.site_code, set()) else "unknown" if not row.internal_sku_id else "linked",
                "stock_sales_reason": "有库存，未关联本国家平台商品" if row.internal_sku_id in unlisted_by_country.get(row.site_code, set()) and row_risk == "stock_no_sales" else "",
                "sales_units_30d": sales_units.get(row.site_code, {}).get(row.internal_sku_id, 0)
                if risk != "sales_unknown" else None,
            } if sales_report else {}),
            "available_qty": row.available_qty,
            "reserved_qty": row.reserved_qty,
            "risk": row_risk,
            "mapping_status": "mapped" if row.internal_sku_id else "unmapped",
            "snapshot_at_utc": row.snapshot_at_utc,
        })

    return {
        "refreshed_at": refreshed_at,
        "freshness": {"status": freshness_status, "age_hours": age_hours, "refreshed_at": refreshed_at},
        "totals": {
            "sku_count": aggregate["sku_count"],
            "on_hand": aggregate["on_hand"],
            "available": aggregate["available"],
            "reserved": aggregate["reserved"],
            "in_transit": aggregate["in_transit"],
        },
        "risk_counts": {key: aggregate[key] for key in ("out", "low", "locked", "healthy")},
        "mapping_counts": {
            "mapped": aggregate["mapped"],
            "unmapped": aggregate["sku_count"] - aggregate["mapped"],
        },
        "warehouses": warehouses,
        "trend": trend,
        **({"sales_category_counts": category_counts} if sales_report else {}),
        "focus": focus,
        "focus_total": focus_total,
        "focus_limit": focus_limit,
        "focus_offset": focus_offset,
        "focus_risk": risk,
    }


def _inventory_warehouse_options(source, tenant):
    # Project only authorized warehouse IDs before reading their labels. Broad
    # history reads stay index-covered; selective permission scopes stay unhinted.
    warehouse_ids = prefer_inventory_cover(source).order_by().values("warehouse_id")
    return WarehouseMaster.objects.filter(
        tenant=tenant, pk__in=Subquery(warehouse_ids)
    ).order_by("code").values("id", "name", "code")


class InventoryGroupSnapshotSerializer(InventorySnapshotSerializer):
    def to_representation(self, instance):
        result = super().to_representation(instance)
        sku = instance.internal_sku
        result["legacy_sku_code"] = sku.legacy_sku_code if sku else ""
        result["image_url"] = (sku.image_url or "") if sku else ""
        return result


class InventorySnapshotGroupSerializer:
    def __init__(self, rows, *, many, context):
        rows = list(rows)
        images = ProductSKU.objects.in_bulk(row["image_sku_id"] for row in rows if row["image_sku_id"])
        self.data = [
            {
                **{key: value for key, value in row.items() if key != "image_sku_id"},
                "group_key": f'spu:{row["spu_id"]}' if row["spu_id"] else f'source:{row["unmapped_source"]}',
                "image_url": images[row["image_sku_id"]].image_url if row["image_sku_id"] in images else "",
            }
            for row in rows
        ]


_INVENTORY_GROUP_SORT_FIELDS = {"spu_code", "legacy_spu_code", "on_hand_qty", "available_qty", "reserved_qty", "in_transit_qty"}


def _inventory_snapshot_groups(request, queryset, *, page, page_size, ordering):
    # Partition unmapped snapshots by their source code instead of folding them
    # into a single anonymous SPU. The detail lookup uses the same expression.
    fallback = Case(
        When(internal_sku__isnull=True, then=F("source_sku")),
        default=Value(None),
    )
    groups = queryset.order_by().values(
        spu_id=F("internal_sku__spu_id"),
        spu_code=F("internal_sku__spu__spu_code"),
        legacy_spu_code=F("internal_sku__spu__legacy_spu_code"),
        product_name=F("internal_sku__spu__product_name"),
        unmapped_source=fallback,
    ).annotate(
        snapshot_count=Count("pk"),
        image_sku_id=Min("internal_sku_id", filter=Q(internal_sku__image_url__gt="")),
        on_hand_qty=Sum("on_hand_qty"),
        available_qty=Sum("available_qty"),
        reserved_qty=Sum("reserved_qty"),
        in_transit_qty=Sum("in_transit_qty"),
    )
    sort_key = ordering.removeprefix("-")
    direction = [ordering] if sort_key in _INVENTORY_GROUP_SORT_FIELDS else []
    groups = groups.order_by(*direction, F("spu_code").asc(nulls_last=True), "unmapped_source", "spu_id")
    return paginated_data(request, groups, InventorySnapshotGroupSerializer, page=page, page_size=page_size)




def _inventory_analysis_source(request, permission_code):
    return filter_inventory_queryset(
        request.user, permission_code,
        InventorySnapshot.objects.filter(
            tenant=request.user.tenant,
            source_run__tenant=request.user.tenant,
            source_run__sync_job__integration_config__platform="jifeng_wms",
            source_run__sync_job__resource_type="inventory_snapshot",
        ),
        getattr(request, "_permission_resolution_cache", None),
    ).order_by()


def _inventory_analysis_latest_daily(source):
    from django.db import connections
    from django.core.exceptions import EmptyResultSet
    from django.db.models.expressions import RawSQL
    ranked = prefer_inventory_cover(source).order_by().annotate(
        latest_id=F('pk'),latest_site=F('site_code'),latest_warehouse=F('warehouse_id'),
        latest_sku=F('source_sku'),latest_at=F('snapshot_at_utc'),
        latest_day=TruncDate('snapshot_at_utc',tzinfo=UTC),
    ).values('latest_id','latest_site','latest_warehouse','latest_sku','latest_at','latest_day')
    try:sql,params=ranked.query.get_compiler(using=source.db).as_sql()
    except EmptyResultSet:return source.none()
    statement=('WITH scoped AS ('+sql+'), newest AS ('
        'SELECT latest_site,latest_warehouse,latest_sku,latest_day,MAX(latest_at) AS newest_at '
        'FROM scoped GROUP BY latest_site,latest_warehouse,latest_sku,latest_day) '
        'SELECT MAX(s.latest_id) FROM scoped s JOIN newest n ON '
        's.latest_site=n.latest_site AND s.latest_warehouse=n.latest_warehouse '
        'AND s.latest_sku=n.latest_sku AND s.latest_day=n.latest_day AND s.latest_at=n.newest_at '
        'GROUP BY s.latest_site,s.latest_warehouse,s.latest_sku,s.latest_day')
    return source.filter(pk__in=RawSQL(statement,params))


def _inventory_analysis_trend_uncached(source, filtered):
    from django.db import connections
    if connections[source.db].vendor != 'mysql':
        # The bounded materialization below avoids repeated MySQL CTE ranking.
        # Other engines can aggregate the already scoped daily identities once.
        points = filtered.order_by().values('date').annotate(
            total=Coalesce(Sum('on_hand_qty'), 0),
            available_qty=Coalesce(Sum('available_qty'), 0),
            reserved=Coalesce(Sum('reserved_qty'), 0),
        ).order_by('-date')[:14]
        return list(reversed(list(points)))
    # Bound ranking by complete UTC days, not row-sensitive filters. Continue
    # backwards until 14 matching days, so sparse filters retain old semantics.
    from django.db.models.expressions import RawSQL
    days = list(prefer_inventory_cover(source).order_by().annotate(
        day=TruncDate('snapshot_at_utc',tzinfo=UTC)).values_list('day',flat=True).distinct().order_by('-day'))
    result=[]
    for offset in range(0,len(days),14):
        batch=days[offset:offset+14]
        bounds={'snapshot_at_utc__gte':datetime.combine(min(batch),time.min,tzinfo=UTC),
                }
        if max(batch)<date.max:
            bounds['snapshot_at_utc__lt']=datetime.combine(max(batch)+timedelta(days=1),time.min,tzinfo=UTC)
        scoped=prefer_inventory_cover(source).filter(**bounds)
        ranked=_inventory_analysis_latest_daily(scoped)
        identity=next(n.rhs for n in ranked.query.where.children if isinstance(getattr(n,'rhs',None),RawSQL))
        from django.db import connections
        with connections[source.db].cursor() as cursor:
            cursor.execute(identity.sql,identity.params)
            replacement=[row[0] for row in cursor.fetchall()]
        query=filtered.filter(**bounds)
        def replace(node):
            for index,child in enumerate(node.children):
                if hasattr(child,'children'):replace(child)
                elif isinstance(getattr(child,'rhs',None),RawSQL) and 'latest_day' in child.rhs.sql:
                    import copy
                    node.children[index]=copy.copy(child)
                    node.children[index].rhs=replacement
        replace(query.query.where)
        result.extend(query.values('date').annotate(total=Coalesce(Sum('on_hand_qty'),0),
            available_qty=Coalesce(Sum('available_qty'),0),reserved=Coalesce(Sum('reserved_qty'),0)).order_by('-date')[:14-len(result)])
        if len(result)>=14:break
    return list(reversed(result))


def _inventory_analysis_trend(source, filtered):
    # Reauthorize and build the exact scoped queries before each lookup. Never
    # share across different tenant/warehouse/row scopes or search parameters.
    from .inventory_queries import is_broad_inventory_source
    if not is_broad_inventory_source(source):
        return _inventory_analysis_trend_uncached(source,filtered)
    import hashlib
    from django.core.cache import cache
    from django.core.exceptions import EmptyResultSet
    try:
        parts=[query.order_by().query.get_compiler(using=query.db).as_sql() for query in (source,filtered)]
    except EmptyResultSet:return []
    key='inventory-analysis-trend-r2:'+hashlib.sha256(repr((source.db,parts)).encode()).hexdigest()
    try:
        cached=cache.get(key)
        if cached is not None:return cached
    except Exception:pass
    result=_inventory_analysis_trend_uncached(source,filtered)
    try:cache.set(key,result,timeout=20)
    except Exception:pass
    return result


def commerce_inventory_payload(request, permission_code):
    include_virtual = str(request.query_params.get("include_virtual", "true")).lower()
    if include_virtual not in ("true", "false"):
        raise ValidationError({"include_virtual": "请选择是否包含虚拟商品。"})
    queryset = _inventory_source(request, permission_code).select_related("warehouse", "internal_sku", "internal_sku__spu")
    warehouse_source = queryset
    start = _parse_date(request.query_params.get("period_start") or request.query_params.get("date_from"), "period_start")
    end = _parse_date(request.query_params.get("period_end") or request.query_params.get("date_to"), "period_end")
    if start and end and start > end:
        raise ValidationError("开始日期不能晚于结束日期。")
    time_filters = {}
    as_of = _parse_boolean(request.query_params.get("as_of"), "as_of")
    if start and not as_of:
        time_filters["snapshot_at_utc__gte"] = datetime.combine(start, time.min, tzinfo=UTC)
    if end:
        time_filters["snapshot_at_utc__lt"] = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
    queryset = queryset.filter(**time_filters)
    if request.query_params.get("site_code"):
        queryset = queryset.filter(site_code=request.query_params["site_code"])
    if request.query_params.get("warehouse_id"):
        try:
            warehouse_id = int(request.query_params["warehouse_id"])
            if warehouse_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError({"warehouse_id": "仓库 ID 必须为正整数。"}) from None
        queryset = queryset.filter(warehouse_id=warehouse_id)
    trend_source = queryset.filter(snapshot_at_utc__gte=datetime.combine(start, time.min, tzinfo=UTC)) if as_of and start else queryset
    identity_source = queryset
    trend_queryset = _inventory_analysis_latest_daily(trend_source).annotate(date=TruncDate("snapshot_at_utc", tzinfo=UTC))
    queryset = _inventory_latest(queryset).order_by("site_code", "warehouse_id", "source_sku")
    product_type=request.query_params.get("inventory_type")
    if product_type not in (None, "", "physical", "virtual", "unknown"):
        raise ValidationError({"inventory_type": "商品类型不正确。"})
    type_filter = (Q(internal_sku__inventory_type__isnull=True) | Q(internal_sku__inventory_type="")) if product_type == "unknown" else Q(internal_sku__inventory_type=product_type) if product_type else Q()
    if _parse_boolean(request.query_params.get("unmapped_only"), "unmapped_only"):
        type_filter &= Q(internal_sku__isnull=True)
    queryset=queryset.filter(type_filter)
    trend_queryset=trend_queryset.filter(type_filter)
    if request.query_params.get("sku") or request.query_params.get("sku_id"):
        value = request.query_params.get("sku") or request.query_params["sku_id"]
        lookup = "" if _parse_boolean(request.query_params.get("sku_exact"), "sku_exact") else "__icontains"
        mode, mapping_date = request.query_params.get("sku_mode", ""), request.query_params.get("mapping_as_of", "")
        if mode:
            kwargs = dict(tenant_id=request.user.tenant_id, code=value, mode=mode, source_field="source_sku", warehouse_field="warehouse_id", mapping_as_of=mapping_date)
            queryset = filter_sku_codes(queryset, **kwargs)
            trend_queryset = filter_sku_codes(trend_queryset, **kwargs)
            if mode == "related":
                queryset = latest_identity_inventory(queryset, evidence_queryset=identity_source)
                trend_queryset = latest_identity_inventory(trend_queryset, daily=True, evidence_queryset=trend_source)
        else:
            sku_condition = Q(**{"source_sku"+lookup: value}) | Q(**{"seller_sku"+lookup: value}) | Q(**{"internal_sku__sku_code"+lookup: value})
            queryset = queryset.filter(sku_condition)
            trend_queryset = trend_queryset.filter(sku_condition)
    if request.query_params.get("source_sku"):
        kwargs = dict(tenant_id=request.user.tenant_id, code=request.query_params["source_sku"], mode="source", source_field="source_sku")
        queryset = filter_sku_codes(queryset, **kwargs)
        trend_queryset = filter_sku_codes(trend_queryset, **kwargs)
    risk = request.query_params.get("risk") or request.query_params.get("risk_level")
    risk_conditions = {
        "out": Q(available_qty__lte=0),
        "low": Q(available_qty__gt=0, available_qty__lte=5, reserved_qty__lte=F("available_qty")),
        "locked": Q(reserved_qty__gt=F("available_qty"), available_qty__gt=0),
        "healthy": Q(available_qty__gt=5, reserved_qty__lte=F("available_qty")),
    }
    if risk and risk not in risk_conditions:
        raise ValidationError({"risk": "请选择缺货、低库存、锁定偏高或正常。"})
    condition = risk_conditions.get(risk, Q())
    queryset = queryset.filter(condition)
    # Inventory is a stock, not a flow: retain only each SKU's last snapshot per UTC day.
    trend_queryset = trend_queryset.filter(condition)
    if include_virtual == "false":
        # Filter after selecting latest snapshots so older rows cannot reappear.
        queryset = queryset.exclude(internal_sku__inventory_type="virtual")
        trend_queryset = trend_queryset.exclude(internal_sku__inventory_type="virtual")

    detail_view = request.query_params.get("detail_view", "")
    group_key = request.query_params.get("group_key")
    if detail_view not in ("", "spu") or (group_key is not None and detail_view != "spu"):
        raise ValidationError({"detail_view": "请选择有效的库存明细视图。"})
    ordering = request.query_params.get("ordering", "")
    sort_fields = {
        "source_sku": "source_sku", "internal_sku": "internal_sku__sku_code",
        "warehouse_name": "warehouse__name", "warehouse_code": "warehouse__code",
        "on_hand_qty": "on_hand_qty", "available_qty": "available_qty",
        "reserved_qty": "reserved_qty", "in_transit_qty": "in_transit_qty",
        "snapshot_time": "snapshot_at_utc", "risk_label": "risk_rank", "mapping_status": "mapping_rank",
    }
    if ordering and (detail_view != "spu" or group_key is not None):
        sort_key = ordering[1:] if ordering.startswith("-") else ordering
        if sort_key not in sort_fields:
            raise ValidationError({"ordering": "请选择库存明细中支持排序的列。"})
        if sort_key == "risk_label":
            queryset = queryset.annotate(risk_rank=Case(
                When(risk_conditions["out"], then=Value(0)),
                When(risk_conditions["locked"], then=Value(1)),
                When(risk_conditions["low"], then=Value(2)), default=Value(3),
            ))
        elif sort_key == "mapping_status":
            queryset = queryset.annotate(mapping_rank=Case(
                When(internal_sku__isnull=True, then=Value(0)), default=Value(1),
            ))
        field = F(sort_fields[sort_key])
        direction = field.desc(nulls_last=True) if ordering.startswith("-") else field.asc(nulls_last=True)
        queryset = queryset.order_by(direction, "id")
    page, page_size = _pagination(request)
    if detail_view == "spu" and group_key is not None:
        group_type, _, identity = group_key.partition(":")
        if group_type == "spu" and re.fullmatch(r"[1-9][0-9]{0,18}", identity) and int(identity) <= 2**63 - 1:
            queryset = queryset.filter(internal_sku__spu_id=int(identity))
        elif group_type == "source" and len(identity) <= InventorySnapshot._meta.get_field("source_sku").max_length:
            queryset = queryset.filter(internal_sku__isnull=True, source_sku=identity)
        else:
            raise ValidationError({"group_key": "库存快照分组无效。"})
        data = paginated_data(request, queryset, InventoryGroupSnapshotSerializer, page=page, page_size=page_size)
        data["detail_view"] = "sku"
        return data
    if detail_view == "spu" and ordering.removeprefix("-") not in _INVENTORY_GROUP_SORT_FIELDS | {""}:
        raise ValidationError({"ordering": "请选择库存分组中支持排序的列。"})

    warehouse_options = [
        {"value": row["id"], "label": f'{row["name"]}（{row["code"]}）'}
        for row in _inventory_warehouse_options(warehouse_source, request.user.tenant)
    ]
    aggregates = queryset.aggregate(
        total=Coalesce(Sum("on_hand_qty"), 0),
        available=Coalesce(Sum("available_qty"), 0),
        reserved=Coalesce(Sum("reserved_qty"), 0),
        in_transit=Coalesce(Sum("in_transit_qty"), 0),
        pending_putaway=Coalesce(Sum("pending_putaway_qty"), 0),
        defective=Coalesce(Sum("defective_qty"), 0),
        refreshed_at=Max("snapshot_at_utc"),
        result_count=Count("id"),
        mapped_count=Count("id", filter=Q(internal_sku__isnull=False)),
        out_of_stock=Count("id", filter=Q(available_qty__lte=0)),
        low_stock=Count(
            "id",
            filter=Q(
                available_qty__gt=0,
                available_qty__lte=5,
                reserved_qty__lte=F("available_qty"),
            ),
        ),
    )
    result_count = aggregates["result_count"]
    mapped_count = aggregates["mapped_count"]
    out_of_stock = aggregates["out_of_stock"]
    low_stock = aggregates["low_stock"]
    if request.query_params.get('sku_mode') == 'related':
        trend=list(trend_queryset.values('date').annotate(total=Coalesce(Sum('on_hand_qty'),0),
            available_qty=Coalesce(Sum('available_qty'),0),reserved=Coalesce(Sum('reserved_qty'),0)).order_by('-date')[:14])
        trend.reverse()
    else:
        trend = _inventory_analysis_trend(trend_source, trend_queryset)

    if detail_view == "spu":
        data = _inventory_snapshot_groups(request, queryset, page=page, page_size=page_size, ordering=ordering)
    else:
        data = paginated_data(
            request,
            queryset,
            InventorySnapshotSerializer,
            page=page,
            page_size=page_size,
            total_count=result_count,
        )
    data.update({
        "api_status": "connected",
        "dashboard_type": "inventory",
        **({"detail_view": "spu"} if detail_view == "spu" else {}),
        "source_status": "ready" if data["count"] else "pending",
        "warehouse_options": warehouse_options,
        "refreshed_at": aggregates["refreshed_at"],
        "metrics": [
            _metric("inventory_total", "在手库存", aggregates["total"], "件", "最新极风 WMS 快照在手数量。"),
            _metric("inventory_available", "可用库存", aggregates["available"], "件", "最新快照可用数量。"),
            _metric("inventory_reserved", "占用库存", aggregates["reserved"], "件", "最新快照占用数量。"),
            _metric("inventory_in_transit", "在途库存", aggregates["in_transit"], "件", "最新快照在途数量。"),
        ],
        "summary_metrics": [
            {
                "code": "inventory_sku",
                "label": "库存 SKU",
                "value": result_count,
                "unit": "个",
                "change": "当前筛选范围的最新快照",
            },
            {
                "code": "inventory_total",
                "label": "总库存",
                "value": aggregates["total"],
                "unit": "件",
                "change": "极风总库存口径",
            },
            {
                "code": "inventory_available",
                "label": "可用库存",
                "value": aggregates["available"],
                "unit": "件",
                "change": "可直接分配数量",
            },
            {
                "code": "inventory_reserved",
                "label": "锁定库存",
                "value": aggregates["reserved"],
                "unit": "件",
                "change": "已锁定待履约数量",
            },
            {
                "code": "inventory_flow",
                "label": "在途 / 待上架",
                "value": f"{aggregates['in_transit']} / {aggregates['pending_putaway']}",
                "change": "入库链路中的库存",
            },
            {
                "code": "inventory_risk",
                "label": "风险 SKU",
                "value": out_of_stock + low_stock,
                "unit": "个",
                "change": f"缺货 {out_of_stock} · 低库存 {low_stock}",
            },
        ],
        "quality": {
            "score": round(mapped_count * 100 / result_count) if result_count else 0,
            "mapped_count": mapped_count,
            "total_count": result_count,
            "status": "healthy" if result_count and mapped_count == result_count else ("warning" if result_count else "pending"),
            "metric_version": "inventory_snapshot.v1",
            "refreshed_at": aggregates["refreshed_at"],
        },
        "trend": trend,
        "definition": {
            "inventory_basis": "Latest Jifeng WMS inventory_snapshot per site, warehouse and SKU.",
            "risk_basis": "out: available<=0; low: 1-5; locked: reserved>available; healthy: available>5."
        },
    })
    return data


def annotate_sync_source_details(queryset):
    """Fetch sync-source summary fields with correlated subqueries, not per-row queries."""
    latest_run = SyncRun.objects.filter(sync_job_id=OuterRef("pk")).order_by("-started_at", "-id")
    latest_success = SyncRun.objects.filter(
        sync_job_id=OuterRef("pk"), status=SyncRun.Status.SUCCESS,
    ).order_by("-finished_at")
    first_cursor = SyncCursor.objects.filter(sync_job_id=OuterRef("pk")).order_by("cursor_key")
    return queryset.annotate(
        quality_latest_run_status=Subquery(latest_run.values("status")[:1]),
        quality_latest_run_fetched_count=Subquery(latest_run.values("fetched_count")[:1]),
        quality_latest_run_error_code=Subquery(latest_run.values("error_code")[:1]),
        quality_latest_success_at=Subquery(latest_success.values("finished_at")[:1]),
        quality_first_cursor_value=Subquery(first_cursor.values("cursor_value")[:1]),
    )


class SalesDataQualityView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.data_quality.view"

    def get(self, request):
        orders = _scoped_orders(request, self.read_permission_code)
        refunds = _scoped_refunds(request, self.read_permission_code)
        if request.query_params.get("catalog") == "quality":
            # The quality screen has a distinct read permission from the general
            # sales workspace. Return its filter catalog under that permission
            # and the same fact scope, without running the quality aggregates.
            from .filter_catalog import sales_filter_catalog

            can_view_sync = (
                check_user_permission(request.user, "sales_management.sync.view")
                and bool(get_permission_data_scopes(request.user, "sales_management.sync.view"))
            )
            sync_jobs = SyncJob.objects.none()
            if can_view_sync:
                sync_jobs = filter_sync_job_queryset(
                    request.user,
                    "sales_management.sync.view",
                    SyncJob.objects.filter(tenant=request.user.tenant),
                )
            catalog = sales_filter_catalog(orders, refunds, sync_jobs, dimensions_only=request.query_params.get("projection") == "dimensions")
            catalog.update({
                "api_status": "connected",
                "coverage_authorized": can_view_sync,
                "coverage_status": "available" if can_view_sync else "not_authorized",
            })
            return success_response(catalog)
        issues = APIDataQualityCheck.objects.filter(tenant=request.user.tenant).select_related("sync_log__task")
        issues = filter_quality_queryset(request.user, self.read_permission_code, issues)
        sources = SyncJob.objects.none()
        if check_user_permission(request.user, "sales_management.sync.view"):
            sources = filter_sync_job_queryset(
                request.user,
                "sales_management.sync.view",
                SyncJob.objects.filter(tenant=request.user.tenant).select_related("integration_config"),
            )
            handoff_sources = sources.filter(
                integration_config__account_alias__startswith="sqlite-import:jifeng_wms:"
            )
            if handoff_sources.exists():
                sources = handoff_sources.order_by("integration_config__account_alias")
            sources = annotate_sync_source_details(sources)
        issue_rows = list(issues[:100])
        numeric_store_ids = set()
        store_codes = set()
        for issue in issue_rows:
            config = issue.sync_log.task.config if isinstance(issue.sync_log.task.config, dict) else {}
            store_id = str(config.get("store_id") or "").strip()
            if store_id.isascii() and store_id.isdecimal() and 0 < len(store_id) <= 18 and int(store_id) > 0:
                numeric_store_ids.add(int(store_id))
            store_code = str(config.get("store_code") or "").strip()
            if store_code:
                store_codes.add(store_code)
        store_identity_by_ref = {}
        if numeric_store_ids or store_codes:
            store_lookup = Q()
            if numeric_store_ids:
                store_lookup |= Q(pk__in=numeric_store_ids)
            if store_codes:
                store_lookup |= Q(code__in=store_codes)
            ambiguous_refs = set()

            def add_store_identity(reference, identity):
                if reference in ambiguous_refs:
                    return
                current = store_identity_by_ref.get(reference)
                if current is not None and current != identity:
                    store_identity_by_ref.pop(reference, None)
                    ambiguous_refs.add(reference)
                else:
                    store_identity_by_ref[reference] = identity

            authorized_stores = filter_quality_store_queryset(request.user, self.read_permission_code,
                StoreMaster.objects.filter(tenant=request.user.tenant))
            for store in authorized_stores.filter(store_lookup).values(
                "id", "code", "name",
            ):
                identity = {"code": store["code"], "name": store["name"] or "门店名称未维护"}
                add_store_identity(f"id:{store['id']}", identity)
                add_store_identity(f"code:{store['code']}", identity)
        if request.query_params.get("include_summary") == "false":
            data = {
                "source_status": "unknown",
                "refreshed_at": None,
                "definition": {
                    "currency_basis": "按来源币种分别展示",
                    "data_scope": "当前租户、当前角色及授权门店",
                },
                "quality": _sales_quality_not_evaluated(),
                "summary_metrics": [],
                "summary_status": "not_requested",
            }
        else:
            data = _sales_page_context(
                orders, refunds,
                quality_projection=request.query_params.get("summary_projection") == "quality",
            )
        data.update({
            "api_status": "connected",
            "issues": DataQualityIssueSerializer(issue_rows, many=True, context={"store_identity_by_ref": store_identity_by_ref}).data,
            "sources": SyncSourceSerializer(sources[:100], many=True).data,
            "counts": dict(issues.values_list("status").annotate(count=Count("id"))),
        })
        return success_response(data)


class DataLinkageStatusView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.data_quality.view"

    def get(self, request):
        tenant = request.user.tenant
        orders = _scoped_orders(request, self.read_permission_code)
        refunds = _scoped_refunds(request, self.read_permission_code)
        inventory = filter_inventory_queryset(
            request.user,
            self.read_permission_code,
            InventorySnapshot.objects.filter(tenant=tenant),
        )
        jobs = filter_sync_job_queryset(
            request.user,
            self.read_permission_code,
            SyncJob.objects.filter(tenant=tenant),
        )
        runs = SyncRun.objects.filter(tenant=tenant, sync_job__in=jobs)
        authorizations = MarketplaceStoreAuthorization.objects.filter(tenant=tenant)
        mappings = MarketplaceStoreMapping.objects.filter(tenant=tenant)

        counts = {
            "stores": StoreMaster.objects.filter(tenant=tenant).count(),
            "warehouses": WarehouseMaster.objects.filter(tenant=tenant).count(),
            "authorizations": authorizations.count(),
            "store_mappings": mappings.count(),
            "unmapped_authorizations": authorizations.filter(store_mappings__isnull=True).count(),
            "sync_jobs": jobs.count(),
            "sync_runs": runs.count(),
            "failed_runs": runs.filter(status=SyncRun.Status.FAILED).count(),
            "orders": orders.count(),
            "refunds": refunds.count(),
            "inventory_snapshots": inventory.count(),
        }
        latest_success = runs.filter(status=SyncRun.Status.SUCCESS).aggregate(value=Max("finished_at"))["value"]

        steps = [
            {
                "key": "masterdata",
                "label": "本地基础档案",
                "status": "ready" if counts["stores"] and counts["warehouses"] else "pending",
                "count": counts["stores"] + counts["warehouses"],
                "note": f"租户 {tenant.id} · {counts['stores']} 个店铺 · {counts['warehouses']} 个仓库",
                "href": "/master-data/stores",
            },
            {
                "key": "authorization",
                "label": "授权映射",
                "status": "partial" if counts["unmapped_authorizations"] else ("ready" if counts["authorizations"] else "pending"),
                "count": counts["authorizations"],
                "note": f"{counts['store_mappings']} 个已映射 · {counts['unmapped_authorizations']} 个待映射",
                "href": "/integrations/configs",
            },
            {
                "key": "sync",
                "label": "同步运行",
                "status": "partial" if counts["failed_runs"] else ("ready" if latest_success else "pending"),
                "count": counts["sync_runs"],
                "note": f"{counts['sync_jobs']} 个任务 · {counts['failed_runs']} 次失败",
                "href": "/integrations/sync-runs",
            },
            {
                "key": "facts",
                "label": "业务事实",
                "status": "partial" if not counts["refunds"] else "ready",
                "count": counts["orders"] + counts["refunds"] + counts["inventory_snapshots"],
                "note": f"订单 {counts['orders']} · 退款 {counts['refunds']} · 库存 {counts['inventory_snapshots']}",
                "href": "/sales-management/overview",
            },
        ]
        issues = []
        if counts["unmapped_authorizations"]:
            issues.append({"code": "STORE_MAPPING_MISSING", "count": counts["unmapped_authorizations"], "message": "存在已授权但未完成店铺档案映射的记录。"})
        if counts["failed_runs"]:
            issues.append({"code": "SYNC_RUN_FAILED", "count": counts["failed_runs"], "message": "存在失败的同步运行，需要在 API 数据接入中复核。"})
        if not counts["refunds"]:
            issues.append({"code": "REFUND_FACT_EMPTY", "count": 0, "message": "退款退货事实表尚无数据。"})
        return success_response({
            "api_status": "connected",
            "tenant_id": tenant.id,
            "source_status": "ready" if all(step["status"] == "ready" for step in steps) else "partial",
            "latest_success_at": latest_success,
            "steps": steps,
            "counts": counts,
            "issues": issues,
        })


class SalesExportCollectionView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "sales_management.export"
    write_permission_code = "sales_management.export"

    def get(self, request):
        if request.query_params.get('job_id'):
            try:
                job_id = int(request.query_params['job_id'])
                if job_id <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                raise ValidationError({'job_id': '无效的导出任务编号。'}) from None
            from apps.reports.sales_archive_exports import get_job
            return success_response(get_job(request.user, job_id))
        queryset = visible_export_requests(request.user, "sales_management.export")
        page, page_size = _pagination(request)
        return success_response(paginated_data(request, queryset, SalesExportRequestSerializer, page=page, page_size=page_size))

    def post(self, request):
        if request.data.get('file_format') == 'zip':
            from apps.reports.sales_archive_exports import create_job
            return success_response(create_job(request.user, request.data.get('filters') or {}), status=202)
        export = create_export_request(
            user=request.user,
            report_type="sales_details",
            filters=request.data.get("filters") or {},
            permission_code="sales_management.export",
            file_format=request.data.get("file_format") or "csv",
        )
        return success_response(SalesExportRequestSerializer(export).data, status=201)
