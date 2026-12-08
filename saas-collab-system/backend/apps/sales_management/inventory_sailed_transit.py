"""Background-only, scope-bounded sailed-transit cost rollup.

The caller persists this result in the existing dashboard precompute. Do not
wire this function into an online page request: the cost fingerprint check is
an intentionally batched background calculation.
"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation


VERSION = "sailed-transit-v1"
SAILED_STAGES = ("departed", "arrived_port")


def _decimal(value, *, field):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid {field}")
    if not result.is_finite():
        raise ValueError(f"Invalid {field}")
    return result


def _ids(value):
    if value in (None, ""):
        return None
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, (tuple, list, set)):
        raise ValueError("warehouse_ids must be a list of positive integers")
    result = set()
    for item in value:
        if isinstance(item, bool) or not str(item).isdigit() or int(item) <= 0:
            raise ValueError("warehouse_ids must be a list of positive integers")
        result.add(int(item))
    if len(result) > 1000:
        raise ValueError("Too many warehouse_ids")
    return result


def _currency_rows(values):
    return [dict(currency=currency, value=str(amount))
            for currency, amount in sorted(values.items())]


def _remaining_quantity(shipped, received):
    shipped, received = int(shipped or 0), int(received or 0)
    if received > shipped:
        return None
    return shipped - received


def _eligible_ledger_cost(*, state, fingerprint_valid, unit_cost):
    """Return confirmed/estimate classification; stale and unsupported zeroes fail closed."""
    if not fingerprint_valid or unit_cost is None:
        return None
    amount = _decimal(unit_cost, field="shipped_unit_cost")
    if amount < 0:
        return None
    if state == "confirmed":
        return (amount, False)
    if state == "estimated" and amount > 0:
        return (amount, True)
    return None


def _inventory_scope_is_all(actor):
    from apps.permissions.models import DataScope
    from apps.permissions.services import get_permission_data_scopes
    return bool(actor.is_superuser or any(
        grant['scope_type'] == DataScope.ScopeType.ALL for grant in
        get_permission_data_scopes(actor, 'sales_management.view', resource_code='commerce.inventory')
    ))


def _source_stamp(value):
    from datetime import date, datetime, time, timezone as utc
    from django.utils.dateparse import parse_datetime, parse_date
    if value in (None, ''):
        return None
    if isinstance(value, str):
        value = parse_datetime(value) or parse_date(value)
        if value is None:
            return None
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.min, tzinfo=utc.utc)
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=utc.utc)
    return value.astimezone(utc.utc)


def build_sailed_transit(actor, params, resolve_costs=None):
    """Build amount/coverage for active, sailed, not-yet-received allocations.

    `resolve_costs` is the batched ``resolve_unit_costs`` callback. The actor
    must be the authorized background/precompute principal: supply-chain
    ledger accessors enforce their own order/batch and warehouse permissions.
    """
    if not _inventory_scope_is_all(actor):
        return {'status': 'unavailable', 'reason': 'transit_inventory_scope_allocation_unverified',
                'by_currency': [], 'limitation': '库存授权分支无法证明完整投影到未入库发货分配，未扩大范围或推算分摊。'}
    params = dict(params or {})
    if 'country' not in params and params.get('site_code'):
        params['country'] = params['site_code']
    if 'category' not in params and params.get('category_id'):
        params['category'] = params['category_id']
    warehouse_ids = _ids(params.get("warehouse_ids"))
    include_virtual = str(params.get("include_virtual", "false")).lower() == "true"

    from django.db.models import Q, Sum
    from apps.masterdata.models import CountrySiteMaster, WarehouseMaster
    from apps.supply_chain import logistics
    from apps.supply_chain.models import DispatchAllocation, InboundLine

    tenant_id = actor.tenant_id
    from apps.supply_chain.warehouse_archives import warehouse_refs
    visible_warehouse_ids = set(warehouse_refs(actor).values_list("pk", flat=True))
    batches = logistics.batches_for(actor).filter(
        status="active", departed_at__isnull=False, stage__in=SAILED_STAGES,
    ).filter(Q(planned_warehouse_id__in=visible_warehouse_ids) |
             Q(planned_warehouse_id__isnull=True))

    country_value = params.get("country")
    country_id = None
    if country_value not in (None, ""):
        country = CountrySiteMaster.objects.filter(tenant_id=tenant_id).filter(
            country_code__iexact=str(country_value).strip()).first()
        if country is None and str(country_value).isdigit():
            country = CountrySiteMaster.objects.filter(
                tenant_id=tenant_id, pk=int(country_value)).first()
        if country is None:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"country": "国家不属于当前租户。"})
        country_id = country.pk
        batches = batches.filter(country_id=country_id)

    if warehouse_ids is not None:
        # Explicit IDs are tenant checked here; the batch queryset continues
        # to enforce order/batch visibility for the caller.
        allowed = set(WarehouseMaster.objects.filter(
            tenant_id=tenant_id, pk__in=warehouse_ids).values_list("pk", flat=True))
        if allowed != warehouse_ids:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"warehouse_ids": "包含不属于当前租户的仓库。"})
        if not warehouse_ids.issubset(visible_warehouse_ids):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({"warehouse_ids": "包含不在当前数据范围内的仓库。"})
        batches = batches.filter(planned_warehouse_id__in=warehouse_ids)

    grouped = DispatchAllocation.objects.filter(
        tenant_id=tenant_id,
        membership__batch__in=batches,
        membership__active_guard=True,
        membership__batch__status="active",
        membership__batch__departed_at__isnull=False,
        membership__batch__stage__in=SAILED_STAGES,
        shipment_line__is_active=True,
    )
    category = params.get("category")
    if category not in (None, ""):
        if isinstance(category, bool) or not str(category).isdigit() or int(category) <= 0:
            raise ValueError("category must be a positive category ID")
        grouped = grouped.filter(shipment_line__sku__spu__category_node_id=int(category))
    if not include_virtual:
        grouped = grouped.exclude(shipment_line__sku__inventory_type="virtual")
    if warehouse_ids is not None:
        grouped = grouped.filter(membership__batch__planned_warehouse_id__in=warehouse_ids)
    if country_id is not None:
        grouped = grouped.filter(membership__batch__country_id=country_id)

    allocations = list(grouped.values(
        "membership__batch_id", "shipment_line_id", "shipment_line__sku_id",
        "membership__batch__planned_warehouse_id", "membership__batch__country_code_snapshot",
    ).annotate(shipped_qty=Sum("quantity")).order_by(
        "membership__batch_id", "shipment_line_id"))
    if not allocations:
        return _empty_result()

    batch_ids = {row["membership__batch_id"] for row in allocations}
    line_ids = {row["shipment_line_id"] for row in allocations}
    received = {}
    for row in InboundLine.objects.filter(
        tenant_id=tenant_id, inbound__status="confirmed",
        inbound__batch_id__in=batch_ids, shipment_line_id__in=line_ids,
    ).values("inbound__batch_id", "shipment_line_id").annotate(
        qty=Sum("received_quantity")):
        received[(row["inbound__batch_id"], row["shipment_line_id"])] = int(row["qty"] or 0)

    pending = []
    unassigned_rows = unassigned_qty = anomalies = 0
    for row in allocations:
        shipped = int(row["shipped_qty"] or 0)
        received_qty = received.get((row["membership__batch_id"], row["shipment_line_id"]), 0)
        remaining = _remaining_quantity(shipped, received_qty)
        if remaining is None:
            anomalies += 1
            continue
        if remaining <= 0:
            continue
        warehouse_id = row["membership__batch__planned_warehouse_id"]
        if warehouse_id is None:
            unassigned_rows += 1
            unassigned_qty += remaining
            continue
        pending.append({
            "batch_id": row["membership__batch_id"],
            "shipment_line_id": row["shipment_line_id"],
            "sku_id": row["shipment_line__sku_id"],
            "warehouse_id": warehouse_id,
            "country_code": (row["membership__batch__country_code_snapshot"] or "").upper(),
            "shipped_qty": shipped,
            "received_qty": received_qty,
            "remaining_qty": remaining,
        })

    # The planned warehouse is authoritative for projection scope; prevent a
    # malformed cross-country warehouse assignment from leaking into a country.
    warehouse_country = dict(WarehouseMaster.objects.filter(
        tenant_id=tenant_id,
        pk__in={row["warehouse_id"] for row in pending},
    ).values_list("pk", "country_code"))
    scoped = []
    for row in pending:
        if warehouse_country.get(row["warehouse_id"], "").upper() != row["country_code"]:
            anomalies += 1
            continue
        scoped.append(row)
    pending = scoped

    from apps.supply_chain.cost_ledger import entries_for, fingerprints_for_entries
    entries = list(entries_for(actor, history=False).filter(
        cost_version__batch_id__in=batch_ids,
        cost_version__stage="shipped",
        shipment_line_id__in=line_ids,
    ).select_related("cost_version"))
    fingerprints = fingerprints_for_entries(entries)
    ledger = {}
    for entry in entries:
        version = entry.cost_version
        key = (version.batch_id, entry.shipment_line_id)
        fingerprint = fingerprints.get(("batch", version.batch_id))
        valid = fingerprint is not None and fingerprint == version.input_fingerprint
        eligible = _eligible_ledger_cost(state=version.state,
                                         fingerprint_valid=valid,
                                         unit_cost=entry.shipped_unit_cost)
        if eligible is None:
            continue
        unit_cost, is_estimate = eligible
        if not is_estimate:
            ledger[key] = dict(unit_cost=unit_cost, currency=("CNY" if tenant_id == 1 else ""),
                               is_estimate=False, basis="已核算发货单位成本", source_id=version.pk,
                               source_date=getattr(version, "created_at", None))
        elif key not in ledger or ledger[key]["is_estimate"]:
            ledger[key] = dict(unit_cost=unit_cost, currency=("CNY" if tenant_id == 1 else ""),
                               is_estimate=True, basis="有效指纹的发货成本估算", source_id=version.pk,
                               source_date=getattr(version, "created_at", None))

    needs_reference = [row for row in pending
                       if not (ledger.get((row["batch_id"], row["shipment_line_id"])) or {}).get("currency")]
    pairs = sorted({(row["sku_id"], row["warehouse_id"]) for row in needs_reference
                    if row["sku_id"] is not None})
    references = resolve_costs(tenant_id, pairs) if resolve_costs and pairs else {}

    confirmed_by_currency = defaultdict(Decimal)
    estimated_by_currency = defaultdict(Decimal)
    confirmed_qty = estimated_qty = uncovered_qty = 0
    confirmed_rows = estimated_rows = uncovered_rows = 0
    latest_source_time = None
    bases = set()
    source_ids = set()
    for row in pending:
        cost = ledger.get((row["batch_id"], row["shipment_line_id"]))
        if not cost or not cost.get("currency"):
            reference = references.get((row["sku_id"], row["warehouse_id"])) if row["sku_id"] is not None else None
            if reference:
                unit_cost = _decimal(reference.get("unit_cost"), field="estimated unit cost")
                currency = (reference.get("currency") or "").strip().upper()
                if unit_cost > 0 and currency:
                    cost = dict(unit_cost=unit_cost, currency=currency, is_estimate=True,
                                basis=reference.get("basis") or "同SKU及计划仓参考成本估算",
                                source_id=reference.get("source_id"),
                                source_date=reference.get("source_date"))
        if not cost or not cost.get("currency"):
            uncovered_rows += 1
            uncovered_qty += row["remaining_qty"]
            continue
        amount = cost["unit_cost"] * row["remaining_qty"]
        if cost["is_estimate"]:
            estimated_by_currency[cost["currency"]] += amount
            estimated_qty += row["remaining_qty"]
            estimated_rows += 1
        else:
            confirmed_by_currency[cost["currency"]] += amount
            confirmed_qty += row["remaining_qty"]
            confirmed_rows += 1
        if cost.get("basis"):
            bases.add(cost["basis"])
        if cost.get("source_id") is not None:
            source_ids.add(str(cost["source_id"]))
        stamp = _source_stamp(cost.get("source_date"))
        if stamp and (latest_source_time is None or stamp > latest_source_time):
            latest_source_time = stamp

    total_by_currency = defaultdict(Decimal)
    for currency, value in confirmed_by_currency.items():
        total_by_currency[currency] += value
    for currency, value in estimated_by_currency.items():
        total_by_currency[currency] += value
    rows = len(pending)
    quantity = sum(row["remaining_qty"] for row in pending)
    covered_rows = confirmed_rows + estimated_rows
    covered_qty = confirmed_qty + estimated_qty
    return {
        "status": "available" if uncovered_rows == 0 and anomalies == 0 else "partial",
        "version": VERSION,
        "by_currency": _currency_rows(total_by_currency),
        "confirmed_by_currency": _currency_rows(confirmed_by_currency),
        "estimated_by_currency": _currency_rows(estimated_by_currency),
        "coverage": {
            "rows": rows, "outstanding_quantity": quantity,
            "covered_rows": covered_rows, "covered_quantity": covered_qty,
            "confirmed_rows": confirmed_rows, "confirmed_quantity": confirmed_qty,
            "estimated_rows": estimated_rows, "estimated_quantity": estimated_qty,
            "uncovered_rows": uncovered_rows, "uncovered_quantity": uncovered_qty,
            "ratio": covered_rows / rows if rows else None,
            "quantity_ratio": covered_qty / quantity if quantity else None,
            "denominator": "已开船未到仓、有效分配、扣除同批次同发货行已确认实收后的正剩余数量；未分配计划仓排除并单列",
        },
        "unassigned_warehouse": {"rows": unassigned_rows, "outstanding_quantity": unassigned_qty},
        "constraint_violations": {"receipts_exceed_shipped_or_country_mismatch": anomalies},
        "basis": sorted(bases),
        "source_time": latest_source_time.isoformat() if hasattr(latest_source_time, "isoformat") else latest_source_time,
        "source_count": len(source_ids),
    }


def _empty_result():
    return {
        "status": "available", "version": VERSION, "by_currency": [],
        "confirmed_by_currency": [], "estimated_by_currency": [],
        "coverage": {"rows": 0, "outstanding_quantity": 0, "covered_rows": 0,
                     "covered_quantity": 0, "confirmed_rows": 0, "confirmed_quantity": 0,
                     "estimated_rows": 0, "estimated_quantity": 0, "uncovered_rows": 0,
                     "uncovered_quantity": 0, "ratio": None, "quantity_ratio": None},
        "unassigned_warehouse": {"rows": 0, "outstanding_quantity": 0},
        "constraint_violations": {"receipts_exceed_shipped_or_country_mismatch": 0},
        "basis": [], "source_time": None, "source_count": 0,
    }
