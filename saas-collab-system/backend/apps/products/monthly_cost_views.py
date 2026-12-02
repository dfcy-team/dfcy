"""Read-only monthly ledger and permission-scoped missing-cost export."""
import csv
import io
from datetime import date
from django.db.models import Q, Sum, Count
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from apps.common.responses import success_response
from apps.masterdata.models import WarehouseMaster
from apps.permissions.ui_p6_scopes import permission_scope_configs
from .permissions import IsProductCostViewer

MAX_FILTER_ID = 2**63 - 1

ADDITIVE_FIELDS = (
    "opening_quantity", "opening_amount", "receipt_quantity", "receipt_amount",
    "sales_cost_amount", "historical_sold_adjustment", "other_in_quantity",
    "other_in_amount", "other_out_quantity", "outbound_quantity",
    "closing_quantity", "closing_amount",
)
AMOUNT_FIELDS = (
    "opening_amount", "receipt_amount", "sales_cost_amount",
    "adjustment_amount", "historical_sold_adjustment", "other_in_amount", "closing_amount",
)
NEGATIVE_ROWS = Q(opening_quantity__lt=0) | Q(closing_quantity__lt=0)


def _known_sum(value, null_count=0):
    """Serialize a known partial sum, keeping all-unknown amounts visibly unknown."""
    if value is None and null_count:
        return None
    return str(value if value is not None else 0)


def _is_negative_row(opening_quantity, closing_quantity):
    return opening_quantity < 0 or closing_quantity < 0


def _summary(query):
    """Whole-filter summary; callers pass virtual-excluded ledger queryset."""
    valid_filter = ~NEGATIVE_ROWS
    aggregates = {f"{field}_sum": Sum(field, filter=valid_filter) for field in ADDITIVE_FIELDS}
    aggregates.update({f"{field}_nulls": Count("pk", filter=Q(**{f"{field}__isnull": True}) & ~NEGATIVE_ROWS)
                       for field in AMOUNT_FIELDS})
    aggregates.update({
        "row_count": Count("pk", filter=valid_filter),
        "spu_count": Count("sku__spu_id", distinct=True, filter=valid_filter),
        "sku_count": Count("sku_id", distinct=True, filter=valid_filter),
        "warehouse_count": Count("warehouse_id", distinct=True, filter=valid_filter),
        "missing_cost_count": Count("pk", filter=valid_filter & Q(is_complete=False)),
        "excluded_negative_rows": Count("pk", filter=NEGATIVE_ROWS),
        "excluded_negative_opening_quantity": Sum("opening_quantity", filter=Q(opening_quantity__lt=0)),
        "excluded_negative_closing_quantity": Sum("closing_quantity", filter=Q(closing_quantity__lt=0)),
        "unvalued_closing_rows": Count("pk", filter=valid_filter & Q(closing_amount__isnull=True)),
        "unvalued_closing_quantity": Sum("closing_quantity", filter=valid_filter & Q(closing_amount__isnull=True)),
    })
    values = query.aggregate(**aggregates)
    return {
        "spu_count": values["spu_count"], "sku_count": values["sku_count"],
        "warehouse_count": values["warehouse_count"], "row_count": values["row_count"],
        "missing_cost_count": values["missing_cost_count"],
        "excluded_negative_rows": values["excluded_negative_rows"],
        "excluded_negative_opening_quantity": _known_sum(abs(values["excluded_negative_opening_quantity"] or 0)),
        "excluded_negative_closing_quantity": _known_sum(abs(values["excluded_negative_closing_quantity"] or 0)),
        "unvalued_closing_rows": values["unvalued_closing_rows"],
        "unvalued_closing_quantity": _known_sum(values["unvalued_closing_quantity"]),
        "amounts_incomplete": {field: values[f"{field}_nulls"] for field in AMOUNT_FIELDS},
        **{field: _known_sum(values[f"{field}_sum"], values.get(f"{field}_nulls", 0))
           for field in ADDITIVE_FIELDS},
    }


def _positive_filter_id(value, field):
    if (not value.isascii() or not value.isdigit() or len(value) > 19
            or int(value) <= 0 or int(value) > MAX_FILTER_ID):
        raise ValidationError({field: f"Use a positive {field.removesuffix('_id')} ID."})
    return int(value)


def authorized_warehouses(user):
    configs = permission_scope_configs(user, "products.cost.view", {"warehouse_ids", "site_ids", "regions"},
        allowed_keys={"warehouse_ids", "site_ids", "regions"})
    warehouses = WarehouseMaster.objects.filter(tenant=user.tenant)
    if configs is None:
        return warehouses
    allowed = Q(pk__in=[])
    for config in configs:
        condition = Q()
        if "warehouse_ids" in config:
            condition &= Q(pk__in=config["warehouse_ids"])
        if "regions" in config:
            condition &= Q(country_code__in=config["regions"])
        if "site_ids" in config:
            from apps.masterdata.models import CountrySiteMaster
            codes = CountrySiteMaster.objects.filter(tenant=user.tenant, pk__in=config["site_ids"]).values("country_code")
            condition &= Q(country_code__in=codes)
        allowed |= condition
    return warehouses.filter(allowed)


def _category_filter(query, category_id, tenant_id):
    from .models import ProductCategory
    if category_id == "uncategorized":
        return query.filter(sku__spu__category_node__isnull=True)
    root = _positive_filter_id(category_id, "category_id")
    nodes = ProductCategory.objects.filter(tenant_id=tenant_id).values("pk", "parent_id")
    children = {}
    known = set()
    for node in nodes:
        known.add(node["pk"])
        children.setdefault(node["parent_id"], []).append(node["pk"])
    if root not in known:
        return query.none()
    descendants = {root}
    frontier = [root]
    while frontier:
        next_nodes = children.get(frontier.pop(), [])
        frontier.extend(n for n in next_nodes if n not in descendants)
        descendants.update(next_nodes)
    return query.filter(sku__spu__category_node_id__in=descendants)


def ledger_queryset(request, *, apply_category=True, apply_search=True, apply_identity=True):
    from .monthly_cost_models import MonthlyProductCost
    month = request.query_params.get("month", "")
    try:
        if len(month) != 7:
            raise ValueError()
        parsed = date.fromisoformat(month + "-01")
    except ValueError:
        raise ValidationError({"month": "Use YYYY-MM."})
    query = MonthlyProductCost.objects.filter(tenant=request.user.tenant, month=parsed,
        warehouse__in=authorized_warehouses(request.user)).exclude(sku__inventory_type="virtual").select_related("sku__spu__category_node", "warehouse")
    warehouse = request.query_params.get("warehouse_id")
    if warehouse is not None:
        query = query.filter(warehouse_id=_positive_filter_id(warehouse, "warehouse_id"))
    sku_id = request.query_params.get("sku_id")
    if sku_id is not None and apply_identity:
        query = query.filter(sku_id=_positive_filter_id(sku_id, "sku_id"))
    elif sku_id is not None:
        _positive_filter_id(sku_id, "sku_id")
    spu_id = request.query_params.get("spu_id")
    if spu_id is not None and apply_identity:
        query = query.filter(sku__spu_id=_positive_filter_id(spu_id, "spu_id"))
    elif spu_id is not None:
        _positive_filter_id(spu_id, "spu_id")
    category_id = request.query_params.get("category_id")
    if apply_category and category_id is not None:
        query = _category_filter(query, category_id, request.user.tenant_id)
    search = request.query_params.get("search", "")
    if len(search) > 200:
        raise ValidationError({"search": "Use at most 200 characters."})
    if apply_search and search:
        query = query.filter(Q(sku__sku_code__icontains=search) |
            Q(sku__legacy_sku_code__icontains=search) | Q(sku__product_name__icontains=search) |
            Q(sku__spu__spu_code__icontains=search) | Q(sku__spu__legacy_spu_code__icontains=search) |
            Q(sku__spu__product_name__icontains=search))
    return query


def serialize(record):
    def value(name, fallback=None):
        item = getattr(record, name, fallback)
        return str(item) if item is not None else None
    labels = {"estimated": "暂估", "pending_review": "待核验", "finalized": "已核定"}
    payment_states = {"confirmed": "已确认", "estimated": "暂估", "unknown": "未知"}
    watermark = record.watermark or {}
    spu = record.sku.spu
    category = spu.category_node
    return {"id": record.pk, "sku_id": record.sku_id, "spu_id": spu.pk,
        "spu_code": spu.spu_code, "legacy_spu_code": spu.legacy_spu_code,
        "spu_name": spu.product_name, "category_id": category.pk if category else None,
        "category_name": category.name if category else "未分类", "sku_code": record.sku.sku_code,
        "legacy_sku_code": record.sku.legacy_sku_code, "product_name": record.sku.product_name,
        "warehouse_name": record.warehouse.name, "country": record.warehouse.country_code,
        "month": record.month.isoformat()[:7], "opening_quantity": value("opening_quantity"),
        "opening_amount": value("opening_amount"), "receipt_quantity": value("receipt_quantity"),
        "receipt_amount": value("receipt_amount"), "outbound_quantity": value("outbound_quantity"),
        "closing_quantity": value("closing_quantity"), "closing_amount": value("closing_amount"),
        "sales_cost_amount": value("sales_cost_amount"),
        "historical_sold_adjustment": value("historical_sold_adjustment"),
        "other_in_quantity": value("other_in_quantity"), "other_in_amount": value("other_in_amount"),
        "other_out_quantity": value("other_out_quantity"),
        "unit_cost": value("unit_cost"), "status": record.status, "status_label": labels.get(record.status, record.status),
        "payment_status": payment_states.get(watermark.get("payment_state"), "未知"),
        "payment_estimate": watermark.get("payment_audit", {}).get("snapshot"),
        "reason": getattr(record, "missing_reason", ""), "version": record.version_no,
        "is_complete": record.is_complete}


@api_view(["GET"])
@permission_classes([IsProductCostViewer])
def monthly_cost_collection(request):
    group_by = request.query_params.get("group_by")
    if group_by not in (None, "", "spu"):
        raise ValidationError({"group_by": "Supported value is spu."})
    if group_by == "spu":
        return _monthly_cost_spu_collection(request)
    query = ledger_queryset(request)
    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except ValueError:
        raise ValidationError({"page": "Use an integer."})
    total = query.count()
    rows = query.order_by("sku_id", "warehouse_id")[(page-1)*50:page*50]
    warehouse = request.query_params.get("warehouse_id")
    from .monthly_cost_models import MonthlyCostAdjustment
    month = date.fromisoformat(request.query_params["month"] + "-01")
    adjustments = MonthlyCostAdjustment.objects.filter(tenant=request.user.tenant,
        effective_month=month,
        warehouse__in=authorized_warehouses(request.user)).exclude(sku__inventory_type="virtual")
    if warehouse is not None:
        adjustments = adjustments.filter(warehouse_id=_positive_filter_id(warehouse, "warehouse_id"))
    allocated = adjustments.filter(status="allocated").aggregate(
        count=Count("pk"), inventory=Sum("inventory_amount"), sold=Sum("sold_amount"), delta=Sum("delta_amount"))
    pending = adjustments.exclude(status="allocated").aggregate(count=Count("pk"), delta=Sum("delta_amount"))
    return success_response({"items": [serialize(r) for r in rows], "total": total, "page": page,
        "page_size": 50, "sku_total": total, "categories": [], "uncategorized_count": 0,
        "historical_adjustments": {"allocated_count": allocated["count"],
            "inventory_amount": str(allocated["inventory"] or 0), "sold_amount": str(allocated["sold"] or 0),
            "delta_amount": str(allocated["delta"] or 0), "pending_count": pending["count"],
            "pending_delta_amount": str(pending["delta"] or 0), "warehouse_scope": "authorized; no store allocation"}})


def _monthly_cost_spu_collection(request):
    from .models import ProductCategory
    from .monthly_cost_models import MonthlyCostAdjustment
    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except (TypeError, ValueError):
        raise ValidationError({"page": "Use an integer."})
    base = ledger_queryset(request, apply_category=False, apply_search=False, apply_identity=False)
    category_ids = set(base.exclude(sku__spu__category_node_id__isnull=True).values_list(
        "sku__spu__category_node_id", flat=True).distinct())
    categories_by_id = {c.pk: c for c in ProductCategory.objects.filter(tenant_id=request.user.tenant_id)}
    visible_ids = set()
    for category_pk in category_ids:
        current = categories_by_id.get(category_pk)
        while current and current.pk not in visible_ids:
            visible_ids.add(current.pk)
            current = categories_by_id.get(current.parent_id)
    categories = [{"id": c.pk, "parent_id": c.parent_id, "code": c.code, "name": c.name, "level": c.level}
        for c in sorted((categories_by_id[i] for i in visible_ids), key=lambda c: (c.level, c.code, c.pk))]
    uncategorized_count = base.filter(sku__spu__category_node_id__isnull=True).values("sku__spu_id").distinct().count()
    query = ledger_queryset(request)
    valid_filter = ~NEGATIVE_ROWS
    aggregates = {f"{name}_sum": Sum(name, filter=valid_filter) for name in ADDITIVE_FIELDS}
    aggregates.update({f"{name}_nulls": Count("pk", filter=valid_filter & Q(**{f"{name}__isnull": True}))
                       for name in AMOUNT_FIELDS})
    aggregates["excluded_negative_rows"] = Count("pk", filter=NEGATIVE_ROWS)
    groups = query.order_by().values("sku__spu_id", "sku__spu__spu_code", "sku__spu__legacy_spu_code",
        "sku__spu__product_name", "sku__spu__category_node_id", "sku__spu__category_node__name")
    grouped = groups.annotate(**aggregates, sku_count=Count("sku_id", distinct=True),
        warehouse_count=Count("warehouse_id", distinct=True), row_count=Count("pk"),
        missing_cost_count=Count("pk", filter=Q(is_complete=False))).order_by("sku__spu_id")
    total = grouped.count()
    sku_total = query.count()
    rows = []
    for group in grouped[(page-1)*20:page*20]:
        spu_id = group["sku__spu_id"]
        sums = {field: _known_sum(group[f"{field}_sum"], group.get(f"{field}_nulls", 0))
            for field in ADDITIVE_FIELDS}
        amounts_incomplete = {field: group[f"{field}_nulls"] for field in AMOUNT_FIELDS}
        rows.append({"id": spu_id, "spu_id": spu_id, "spu_code": group["sku__spu__spu_code"],
            "legacy_spu_code": group["sku__spu__legacy_spu_code"], "spu_name": group["sku__spu__product_name"],
            "category_id": group["sku__spu__category_node_id"],
            "category_name": group["sku__spu__category_node__name"] or "未分类",
            "sku_count": group["sku_count"], "warehouse_count": group["warehouse_count"],
            "row_count": group["row_count"], "missing_cost_count": group["missing_cost_count"],
            "excluded_negative_rows": group["excluded_negative_rows"],
            "amounts_incomplete": amounts_incomplete, **sums})
    month = date.fromisoformat(request.query_params["month"] + "-01")
    adjustments = MonthlyCostAdjustment.objects.filter(tenant=request.user.tenant, effective_month=month,
        warehouse__in=authorized_warehouses(request.user)).exclude(sku__inventory_type="virtual")
    warehouse = request.query_params.get("warehouse_id")
    if warehouse is not None:
        adjustments = adjustments.filter(warehouse_id=_positive_filter_id(warehouse, "warehouse_id"))
    allocated = adjustments.filter(status="allocated").aggregate(count=Count("pk"), inventory=Sum("inventory_amount"), sold=Sum("sold_amount"), delta=Sum("delta_amount"))
    pending = adjustments.exclude(status="allocated").aggregate(count=Count("pk"), delta=Sum("delta_amount"))
    return success_response({"items": rows, "total": total, "sku_total": sku_total, "page": page,
        "page_size": 20, "categories": categories, "uncategorized_count": uncategorized_count,
        "summary": _summary(query),
        "historical_adjustments": {"allocated_count": allocated["count"], "inventory_amount": str(allocated["inventory"] or 0),
            "sold_amount": str(allocated["sold"] or 0), "delta_amount": str(allocated["delta"] or 0),
            "pending_count": pending["count"], "pending_delta_amount": str(pending["delta"] or 0),
            "warehouse_scope": "authorized; no store allocation"}})


@api_view(["GET"])
@permission_classes([IsProductCostViewer])
def monthly_cost_missing(request):
    exceptions = request.query_params.get("exceptions") == "1"
    query = ledger_queryset(request)
    if exceptions:
        monetary_nulls = Q()
        for field in AMOUNT_FIELDS:
            monetary_nulls |= Q(**{f"{field}__isnull": True})
        query = query.filter(Q(is_complete=False) | monetary_nulls | NEGATIVE_ROWS)
    else:
        query = query.filter(is_complete=False)
    query = query.order_by("sku_id", "warehouse_id")
    # Bound downloads; never silently truncate an apparently complete export.
    if query.count() > 20000:
        raise ValidationError("Please filter the export by warehouse (maximum 20,000 rows).")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    headers = ["国家", "仓库", "新SKU", "旧SKU", "商品名称", "月份", "月初数量", "出库数量",
        "异常原因" if exceptions else "缺失原因"]
    if exceptions:
        headers.extend(["月末数量", "月末金额", "月加权单价"])
    writer.writerow(headers)
    def safe(value):
        text = str(value or "")
        return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text
    count = 0
    for record in query.iterator(chunk_size=500):
        row = serialize(record)
        if exceptions:
            reasons = []
            if not record.is_complete:
                reasons.append("成本未完整")
            for field in AMOUNT_FIELDS:
                if getattr(record, field) is None:
                    reasons.append(f"{field}为空")
            if _is_negative_row(record.opening_quantity, 0):
                reasons.append("月初数量为负")
            if _is_negative_row(0, record.closing_quantity):
                reasons.append("月末数量为负")
            row["reason"] = "；".join(reasons)
        values = [safe(row[k]) for k in ("country", "warehouse_name", "sku_code", "legacy_sku_code", "product_name", "month", "opening_quantity", "outbound_quantity", "reason")]
        if exceptions:
            values.extend(safe(row[k]) for k in ("closing_quantity", "closing_amount", "unit_cost"))
        writer.writerow(values)
        count += 1
    return success_response({"csv": output.getvalue(), "rows": count})


@api_view(["GET"])
@permission_classes([IsProductCostViewer])
def monthly_cost_warehouses(request):
    return success_response(list(authorized_warehouses(request.user).order_by("country_code", "pk").values("id", "name", "country_code")))
