"""Attach persisted replenishment business balances to formal warning SPUs.

This adapter is intended for the background inventory dashboard precompute only.
It never creates jobs and never calculates replenishment formulas: it aggregates
the signed per-SKU values already stored on the selected completed daily job.
"""
from decimal import Decimal


def _unknown_summary(alert_row, *, reason, warning_item=None, replenishment_item=None):
    warning_item = warning_item or {}
    replenishment_item = replenishment_item or {}
    return {
        "status": "unknown",
        "reason": reason,
        "overall_status": "unknown",
        "available_stock": None,
        "net_demand_quantity": None,
        "surplus_quantity": None,
        "sku_count": None,
        "stock_balance_complete": False,
        "shortage_sku_count": alert_row.get("shortage_sku_count"),
        "warning_run_id": warning_item.get("run_id"),
        "warning_updated_at": warning_item.get("updated_at"),
        "replenishment_job_id": replenishment_item.get("id"),
        "replenishment_business_date": replenishment_item.get("business_date"),
        "strategy_version": replenishment_item.get("strategy_version"),
        "country_id": warning_item.get("country_id") or replenishment_item.get("country_id"),
        "country_code": warning_item.get("country_code") or replenishment_item.get("country_code"),
    }


def _summary_from_metric(alert_row, metric, *, warning_item, replenishment_item):
    sku_count = int(metric["sku_count"] or 0)
    covered = int(metric["stock_balance_coverage_count"] or 0)
    complete = sku_count > 0 and covered == sku_count and metric["net_demand_quantity"] is not None
    net = metric["net_demand_quantity"] if complete else None
    if net is None:
        overall = "unknown"
    elif net < 0:
        overall = "net_surplus"
    elif net > 0:
        overall = "net_need"
    else:
        overall = "balanced"
    return {
        "status": "available" if complete else "unknown",
        "reason": None if complete else "incomplete_stock_balance",
        "overall_status": overall,
        "available_stock": str(metric["available_stock"]) if metric["available_stock"] is not None else None,
        "net_demand_quantity": str(net) if net is not None else None,
        "surplus_quantity": str(metric["surplus_quantity"]) if complete and metric["surplus_quantity"] is not None else None,
        "sku_count": sku_count,
        "stock_balance_coverage_count": covered,
        "stock_balance_complete": complete,
        # This comes from the warning snapshot and remains independent of net SPU need.
        "shortage_sku_count": alert_row.get("shortage_sku_count"),
        "warning_run_id": warning_item.get("run_id"),
        "warning_updated_at": warning_item.get("updated_at"),
        "replenishment_job_id": replenishment_item.get("id"),
        "replenishment_business_date": replenishment_item.get("business_date"),
        "strategy_version": replenishment_item.get("strategy_version"),
        "country_id": warning_item.get("country_id") or replenishment_item.get("country_id"),
        "country_code": warning_item.get("country_code") or replenishment_item.get("country_code"),
    }


def _unknown_metrics(alert_rows, warning_item, replenishment_item, reason):
    for row in alert_rows:
        row["business_summary"] = _unknown_summary(
            row, reason=reason, warning_item=warning_item, replenishment_item=replenishment_item
        )


def _persisted_spu_metrics(actor, job, spu_ids):
    """Aggregate only selected formal-warning SPUs from the completed job."""
    from django.db.models import Case, Count, DecimalField, F, Sum, Value, When
    from django.db.models.fields.json import KeyTextTransform
    from django.db.models.functions import Cast, Coalesce, NullIf
    from django.db.models.expressions import RawSQL
    from apps.products.models import ProductSKU, ProductSPU
    from apps.supply_chain.models import ReplenishmentCalculationRow
    from apps.commerce import country_decisions

    numeric_field = DecimalField(max_digits=30, decimal_places=8)

    def number(path):
        return Cast(NullIf(KeyTextTransform.from_lookup("payload__" + path), Value("null")), numeric_field)

    # Match DailyRows: tenant-owned job candidates intersected with the actor's
    # currently visible country SKUs. This keeps the adapter scoped to its caller.
    visible_ids = country_decisions.skus_for(actor, job.country).values_list("pk", flat=True)
    row_table = ReplenishmentCalculationRow._meta.db_table
    sku_table = ProductSKU._meta.db_table
    spu_table = ProductSPU._meta.db_table
    base = ReplenishmentCalculationRow.objects.extra(
        tables=[sku_table, spu_table],
        where=[
            f"{row_table}.sku_id = {sku_table}.id",
            f"{sku_table}.spu_id = {spu_table}.id",
            f"{sku_table}.tenant_id = %s",
            f"{spu_table}.tenant_id = %s",
        ],
        params=[job.tenant_id, job.tenant_id],
    ).filter(
        job=job,
        sku_id__in=job.candidate_ids,
    ).filter(sku_id__in=visible_ids)
    base = base.annotate(report_spu_id=RawSQL(f"{sku_table}.spu_id", [])).filter(report_spu_id__in=spu_ids)
    signed = number("business_decision__stock_balance_quantity")
    available = Coalesce(
        number("available_stock"),
        number("recognized_reference__observed_available_stock"),
        output_field=numeric_field,
    )
    return {
        row["report_spu_id"]: row
        for row in base.annotate(signed_balance=signed, known_available=available)
        .order_by()
        .values("report_spu_id")
        .annotate(
            sku_count=Count("pk"),
            stock_balance_coverage_count=Count("signed_balance"),
            net_demand_quantity=Sum("signed_balance"),
            surplus_quantity=Sum(
                Case(
                    When(signed_balance__lt=0, then=-F("signed_balance")),
                    When(signed_balance__isnull=False, then=Value(0)),
                    default=Value(None),
                    output_field=numeric_field,
                )
            ),
            available_stock=Sum("known_available"),
        )
    }


def _attach_warning_counts(actor, warning_item, rows):
    """Count actual forecast-shortage variants in the exact published run."""
    from django.db.models import Count, Q
    from apps.alerts.models import InventoryWarningRow

    run_id = warning_item.get("run_id")
    country_id = warning_item.get("country_id")
    ids = {row.get("spu_id") for row in rows if row.get("spu_id") is not None}
    if not run_id or not country_id or not ids:
        return
    metrics = {
        metric["spu_id"]: metric
        for metric in InventoryWarningRow.objects.filter(
            run_id=run_id, run__tenant_id=actor.tenant_id,
            run__country_id=country_id, run__status__in=["ready", "partial"],
            spu_id__in=ids, spu__tenant_id=actor.tenant_id,
            sku__tenant_id=actor.tenant_id,
        ).order_by().values("spu_id").annotate(
            warning_sku_count=Count("sku_id", distinct=True),
            shortage_sku_count=Count("sku_id", filter=Q(forecast_stockout=True), distinct=True),
        )
    }
    for row in rows:
        metric = metrics.get(row.get("spu_id"))
        if metric is not None:
            row["shortage_sku_count"] = metric["shortage_sku_count"]
            row["warning_sku_count"] = metric["warning_sku_count"]


def attach_spu_business(actor, alert_items, replenishment_items):
    """Mutate formal alert rows with an independent persisted SPU balance summary.

    Only SPUs already present in ``alert_items[*].results`` are considered.
    Warning and daily replenishment snapshots retain separate identities/dates.
    Rows without a matching current complete daily job or complete persisted
    signed balances are explicitly unknown; this function never substitutes 0.
    """
    from apps.supply_chain.daily_replenishment import daily_job_for_actor

    replenishment_by_country = {
        item.get("country_id"): item
        for item in replenishment_items
        if item.get("country_id") is not None
    }
    for warning_item in alert_items:
        rows = warning_item.get("results") or []
        if not rows:
            continue
        # Whole-SPU totals are not safely inferable from a partially visible SKU set.
        from .inventory_sailed_transit import _inventory_scope_is_all
        if not _inventory_scope_is_all(actor):
            _unknown_metrics(rows, warning_item, {}, "whole_spu_inventory_scope_unverified")
            continue
        # A verified ALL inventory branch may count the complete warning SPU;
        # restricted branches exited above without widening their existing rows.
        _attach_warning_counts(actor, warning_item, rows)
        country_id = warning_item.get("country_id")
        replenishment_item = replenishment_by_country.get(country_id)
        if warning_item.get("status") not in {"available", "partial"}:
            _unknown_metrics(rows, warning_item, replenishment_item or {}, "warning_snapshot_unavailable")
            continue
        if not replenishment_item or replenishment_item.get("status") != "available":
            _unknown_metrics(rows, warning_item, replenishment_item or {}, "daily_replenishment_unavailable")
            continue

        raw_job_id = replenishment_item.get("id")
        vm_job_id = replenishment_item.get("job_id")
        if raw_job_id is None and vm_job_id:
            raw_job_id = "daily:" + str(vm_job_id)
        if not isinstance(raw_job_id, str) or not raw_job_id.startswith("daily:"):
            _unknown_metrics(rows, warning_item, replenishment_item, "daily_replenishment_identity_missing")
            continue
        try:
            if vm_job_id:
                from apps.masterdata.models import CountrySiteMaster
                from .inventory_dashboard_formal_cards import _latest_daily
                from django.utils import timezone
                country = CountrySiteMaster.objects.get(tenant_id=actor.tenant_id, pk=country_id)
                job = _latest_daily(actor, country, timezone.now())
                if job is None or str(job.pk) != str(vm_job_id):
                    raise ValueError("Formal daily snapshot changed")
            else:
                job = daily_job_for_actor(actor, raw_job_id.removeprefix("daily:"))
        except Exception:
            _unknown_metrics(rows, warning_item, replenishment_item, "daily_replenishment_not_authorized_or_expired")
            continue
        if job.tenant_id != actor.tenant_id or job.country_id != country_id:
            _unknown_metrics(rows, warning_item, replenishment_item, "daily_replenishment_scope_mismatch")
            continue

        ids = {row.get("spu_id") for row in rows if row.get("spu_id") is not None}
        if not ids:
            _unknown_metrics(rows, warning_item, replenishment_item, "warning_spu_identity_missing")
            continue
        metrics = _persisted_spu_metrics(actor, job, ids)
        context = {
            "replenishment_job_id": raw_job_id,
            "replenishment_business_date": job.business_date.isoformat() if job.business_date else None,
            "strategy_version": job.strategy_version,
        }
        for row in rows:
            metric = metrics.get(row.get("spu_id"))
            if metric is None:
                row["business_summary"] = _unknown_summary(
                    row, reason="no_matching_daily_spu_rows", warning_item=warning_item,
                    replenishment_item=replenishment_item,
                )
            else:
                row["business_summary"] = _summary_from_metric(
                    row, metric, warning_item=warning_item, replenishment_item=replenishment_item
                )
            row["business_summary"].update(context)
    return alert_items
