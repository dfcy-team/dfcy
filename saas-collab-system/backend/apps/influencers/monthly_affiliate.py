"""Affiliate replay with a one-month settlement lag and ordered BD reconciliation."""

from datetime import timedelta
import logging

from django.contrib.auth import get_user_model
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.integrations.history_schedule import BEIJING
from apps.integrations.history_sync import AFFILIATE_MONTH_KEY, create_history_batch, scoped_jobs
from apps.integrations.models import HistorySyncBatch, SyncJob
from apps.permissions.services import check_user_permission, get_permission_data_scopes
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
        integration_config__tenant_id=tenant_id, store_authorization__tenant_id=tenant_id,
        store_authorization__store__tenant_id=tenant_id,
        store_authorization__platform="tiktok", store_authorization__status="active",
        store_authorization__store__status="active", is_enabled=True,
    ).exclude(status="disabled")


def _full_coverage(batch):
    if (batch.start_date.day != 1 or (batch.end_date + timedelta(days=1)).day != 1
            or (batch.start_date.year, batch.start_date.month) != (batch.end_date.year, batch.end_date.month)
            or batch.idempotency_key != AFFILIATE_MONTH_KEY + batch.start_date.strftime('%Y-%m')):
        return False
    expected = set(batch.task_controls.values_list('sync_job_id', flat=True))
    if not expected: return False
    days = [(batch.start_date + timedelta(days=n)).isoformat()
        for n in range((batch.end_date - batch.start_date).days + 1)]
    by_job = {}
    for segment in batch.segments.select_related('sync_job__store_authorization__store', 'sync_job__integration_config').order_by('sync_job_id', 'sequence'):
        scope = segment.scope if isinstance(segment.scope, dict) else {}
        local_dates = scope.get('local_dates')
        frozen = scope.get('_frozen_adapter_plan') or {}
        store = segment.sync_job.store_authorization.store if segment.sync_job.store_authorization_id else None
        if (segment.status != 'success' or segment.sync_job.resource_type != 'affiliate_order'
                or segment.sync_job.integration_config.platform != 'tiktok'
                or not isinstance(local_dates, list) or not 1 <= len(local_dates) <= 7
                or scope.get('_tiktok_history_policy') != 'local_day_v1'
                or not isinstance(frozen, dict) or frozen.get('days') != local_dates or not store
                or frozen.get('store_id') != store.pk or frozen.get('timezone') != store.timezone
                or scope.get('store_id') != store.pk or scope.get('store_timezone') != store.timezone):
            return False
        group = by_job.setdefault(segment.sync_job_id, [])
        if segment.sequence != len(group)+1: return False
        group.append(local_dates)
    return set(by_job) == expected and all([day for group in groups for day in group] == days for groups in by_job.values())


def month_close_stage(batch):
    if batch.segments.filter(status="failed").exists() or batch.status == "failed":
        return "orders_failed"
    if batch.status != "completed":
        return "orders_pending"
    if not _full_coverage(batch):
        return "order_coverage_incomplete"
    state = AffiliateImportState.objects.filter(
        tenant_id=batch.tenant_id, source=_state_source(batch),
    ).first()
    if state and state.cursor == "complete":
        return "performance_incomplete" if state.last_error_code else "complete"
    return "performance_pending" if state and state.cursor == "attributed" else "attribution_pending"


def _state_source(batch):
    # Do not adopt another environment's old month-only completion record.
    return f'bdmv1:{batch.start_date:%Y-%m}:{batch.pk}'


def _unfinished_prior_batch(tenant_id, current_start):
    from django.db.models import CharField, Exists, OuterRef, Value
    from django.db.models.functions import Cast, Concat
    completed = AffiliateImportState.objects.filter(tenant_id=OuterRef('tenant_id'),
        source__startswith='bdmv1:', source__endswith=Concat(Value(':'), Cast(OuterRef('pk'), CharField())),
        cursor='complete')
    return HistorySyncBatch.objects.filter(tenant_id=tenant_id,
        idempotency_key__startswith=AFFILIATE_MONTH_KEY, start_date__lt=current_start,
        status__in=('running', 'paused', 'completed')).annotate(
            _bd_complete=Exists(completed)).filter(_bd_complete=False).order_by('start_date', 'pk').first()


@transaction.atomic
def _advance_bd(tenant_id, batch):
    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    state, _ = AffiliateImportState.objects.select_for_update().get_or_create(
        tenant=tenant, source=_state_source(batch),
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
    if not getattr(settings, 'MONTHLY_AFFILIATE_REFRESH_ENABLED', False):
        return 'disabled'
    if (tenant_id, actor_id) not in enrollments(getattr(settings, 'MONTHLY_AFFILIATE_REFRESH_ACTORS', '')):
        return 'not_enrolled'
    now = now or timezone.now()
    start, end = settlement_month(now)
    actor = get_user_model().objects.filter(
        pk=actor_id, tenant_id=tenant_id, is_active=True, user_type="internal",
    ).first()
    if actor is None or not all(check_user_permission(actor, code) for code in PERMISSIONS):
        return "actor_not_authorized"
    # The ordered BD refresh is tenant-wide. A scoped BD viewer must never
    # acquire a tenant-wide write projection just by enrolling a source job.
    if not actor.is_superuser and any(not any(s['scope_type'] == 'all' for s in
            get_permission_data_scopes(actor, code)) for code in PERMISSIONS[2:]):
        return 'actor_not_authorized'
    key = AFFILIATE_MONTH_KEY + start.strftime("%Y-%m")
    batch = _unfinished_prior_batch(tenant_id, start)
    if batch is not None:
        start, end = batch.start_date, batch.end_date
    else:
        batch = HistorySyncBatch.objects.filter(tenant_id=tenant_id, idempotency_key=key).first()
    if batch is None:
        local = now.astimezone(BEIJING)
        if not (local.day <= 7 and local.hour >= 22):
            return "waiting_creation_window"
        from apps.integrations.management.commands.plan_tiktok_affiliate_month import _eligible_jobs
        expected_ids = list(_jobs(tenant_id).order_by('pk').values_list('pk', flat=True)[:101])
        if len(expected_ids) > 100: return 'job_limit_exceeded'
        jobs = list(_eligible_jobs(actor).filter(pk__in=expected_ids).order_by('pk'))
        if {job.pk for job in jobs} != set(expected_ids): return 'actor_not_authorized'
        ids = [job.pk for job in jobs]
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
    job_ids = set(batch.task_controls.values_list("sync_job_id", flat=True))
    if not job_ids or set(scoped_jobs(actor, ORDER_PERMISSIONS).filter(pk__in=job_ids).values_list("pk", flat=True)) != job_ids:
        return "actor_not_authorized"
    if (batch.start_date, batch.end_date) != (start, end) or not _full_coverage(batch):
        return "order_coverage_incomplete"
    try:
        return _advance_bd(tenant_id, batch)
    except APIException as exc:
        logger.warning("Monthly BD reconciliation deferred: tenant=%s reason=%s", tenant_id, exc.__class__.__name__)
        return "bd_reconciliation_deferred"
