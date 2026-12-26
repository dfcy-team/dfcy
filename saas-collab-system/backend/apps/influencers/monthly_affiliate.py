"""Affiliate replay with a one-month settlement lag and ordered BD reconciliation."""

from datetime import timedelta
import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.history_schedule import BEIJING
from apps.integrations.history_sync import AFFILIATE_MONTH_KEY, create_history_batch, scoped_jobs
from apps.integrations.models import HistorySyncBatch, SyncJob
from apps.permissions.services import check_user_permission
from apps.tenants.models import Tenant

from .attribution import build_bd_performance, refresh_order_attributions
from .models import AffiliateImportState


logger = logging.getLogger(__name__)
MODES = ("strict", "fallback")
ORDER_PERMISSIONS = ("integrations.history.manage", "integrations.run_live_readonly")
PERMISSIONS = (*ORDER_PERMISSIONS, "influencers.outreach.view", "influencers.fulfillment.view")
MONTH_CLOSE_POLICY = {"mode": "night", "start_time": "22:00", "end_time": "00:00"}


def settlement_month(now):
    previous_month_end = now.astimezone(BEIJING).date().replace(day=1) - timedelta(days=1)
    end = previous_month_end.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def enrollments(value):
    entries = []
    for item in filter(None, (part.strip() for part in value.split(","))):
        parts = item.split(":")
        if len(parts) != 2 or any(not p.isascii() or not p.isdecimal() or len(p) > 18 for p in parts):
            raise ValueError("Expected tenant:actor for monthly affiliate refresh")
        entry = tuple(map(int, parts))
        if min(entry) < 1:
            raise ValueError("Expected positive tenant and actor IDs")
        entries.append(entry)
    if len(entries) > 10 or len({entry[0] for entry in entries}) != len(entries):
        raise ValueError("Monthly affiliate refresh accepts up to 10 distinct tenants")
    return entries


def _jobs(tenant_id):
    return SyncJob.objects.filter(
        tenant_id=tenant_id, resource_type="affiliate_order", integration_config__platform="tiktok",
        store_authorization__platform="tiktok", store_authorization__status="active",
        store_authorization__store__status="active", is_enabled=True,
    ).exclude(status="disabled")


def _full_coverage(batch):
    days = (batch.end_date - batch.start_date).days + 1
    by_job = {}
    for job_id, sequence, scope, status in batch.segments.values_list("sync_job_id", "sequence", "scope", "status"):
        if (status != "success" or not isinstance(scope, dict) or not 1 <= sequence <= days
                or scope.get("affiliate_day") != (batch.start_date + timedelta(days=sequence - 1)).isoformat()):
            return False
        by_job.setdefault(job_id, set()).add(sequence)
    return bool(by_job) and all(len(sequences) == days for sequences in by_job.values())


def month_close_stage(batch):
    if batch.segments.filter(status="failed").exists() or batch.status == "failed":
        return "orders_failed"
    if batch.status != "completed":
        return "orders_pending"
    if not _full_coverage(batch):
        return "order_coverage_incomplete"
    state = AffiliateImportState.objects.filter(
        tenant_id=batch.tenant_id, source=f"bd_month_close:{batch.start_date:%Y-%m}",
    ).first()
    if state and state.cursor == "complete":
        return "performance_incomplete" if state.last_error_code else "complete"
    return "performance_pending" if state and state.cursor == "attributed" else "attribution_pending"


@transaction.atomic
def _advance_bd(tenant_id, batch):
    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    state, _ = AffiliateImportState.objects.select_for_update().get_or_create(
        tenant=tenant, source=f"bd_month_close:{batch.start_date:%Y-%m}",
    )
    if state.cursor == "complete":
        return "performance_incomplete" if state.last_error_code else "complete"
    window = {"tenant": tenant, "start_date": batch.start_date, "end_date": batch.end_date}
    if state.cursor != "attributed":
        remaining_deletions = 10000
        for mode in MODES:
            result = refresh_order_attributions(**window, attribution=mode, deletion_limit=remaining_deletions)
            remaining_deletions -= result["deleted"]
        state.cursor = "attributed"
    else:
        # The report is computed on read. Check both views without persisting financial totals.
        reports = [build_bd_performance(**window, attribution=mode) for mode in MODES]
        diagnostics = reports[0]["eligibility_diagnostic"]
        state.last_row_count = diagnostics["order_row_count"]
        incomplete = not all(
            report["eligibility_diagnostic"]["eligibility_complete"] and not report["rate_missing"]
            and not any(report["zero_gmv_diagnostic"][key] for key in (
                "missing_estimated_commission_base_count", "missing_actual_standard_commission_count",
                "missing_actual_ads_commission_count", "missing_sample_cost_count",
            ))
            for report in reports
        )
        state.last_error_code = "PERFORMANCE_SOURCE_INCOMPLETE" if incomplete else ""
        state.cursor = "complete"
    state.save(update_fields=["cursor", "last_row_count", "last_error_code", "updated_at"])
    return "performance_incomplete" if state.last_error_code else state.cursor


def run_monthly_refresh(tenant_id, actor_id, *, now=None):
    now = now or timezone.now()
    start, end = settlement_month(now)
    actor = get_user_model().objects.filter(
        pk=actor_id, tenant_id=tenant_id, is_active=True, user_type="internal",
    ).first()
    if actor is None or not all(check_user_permission(actor, code) for code in PERMISSIONS):
        return "actor_not_authorized"
    key = AFFILIATE_MONTH_KEY + start.strftime("%Y-%m")
    batch = HistorySyncBatch.objects.filter(tenant_id=tenant_id, idempotency_key=key).first()
    if batch is None:
        local = now.astimezone(BEIJING)
        if not (local.day <= 7 and local.hour >= 22):
            return "waiting_creation_window"
        ids = list(_jobs(tenant_id).order_by("pk").values_list("pk", flat=True))
        if not ids:
            return "no_enabled_jobs"
        try:
            create_history_batch(actor, {
                "name": f"TikTok affiliate month close {start:%Y-%m}", "job_ids": ids, "idempotency_key": key,
                "start_date": start.isoformat(), "end_date": end.isoformat(),
                "execution_policy": MONTH_CLOSE_POLICY,
            }, affiliate_month=True)
        except APIException as exc:
            logger.warning("Monthly affiliate batch deferred: tenant=%s reason=%s", tenant_id, exc.__class__.__name__)
            return "batch_not_created"
        return "orders_queued"
    if batch.status != "completed":
        if batch.segments.filter(status="failed").exists():
            return "orders_failed"
        return {"failed": "orders_failed", "paused": "orders_paused"}.get(batch.status, "orders_pending")
    job_ids = set(batch.segments.values_list("sync_job_id", flat=True))
    if set(scoped_jobs(actor, ORDER_PERMISSIONS).filter(pk__in=job_ids).values_list("pk", flat=True)) != job_ids:
        return "actor_not_authorized"
    if (batch.start_date, batch.end_date) != (start, end) or not _full_coverage(batch):
        return "order_coverage_incomplete"
    try:
        return _advance_bd(tenant_id, batch)
    except APIException as exc:
        logger.warning("Monthly BD reconciliation deferred: tenant=%s reason=%s", tenant_id, exc.__class__.__name__)
        return "bd_reconciliation_deferred"
