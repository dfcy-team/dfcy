from collections import defaultdict

from django.utils import timezone

from .models import (
    OutreachCycleSentEvidence, OutreachCycleSnapshot, OutreachTask,
    SampleFulfillment, influencer_identity_key,
)
from .outreach_cycle_metrics import _percent
from .outreach_cycle_storage import _local_date, _start
from .scopes import filter_queryset


def count_system_sample_creators(rows):
    """Prefer the stored platform ID; otherwise use the existing identity rule."""
    rows = list(rows)
    ids_by_handle = defaultdict(set)
    keys = []
    for profile_id, platform, handle, external_id in rows:
        key = influencer_identity_key(influencer_id=profile_id, platform=platform, handle=handle)
        identifier = str(external_id or "").strip()
        stable = (identifier if str(platform).lower() == "tiktok" and identifier.isascii()
                  and identifier.isdecimal() and identifier.lstrip("0") else None)
        keys.append((key, stable))
        if stable:
            ids_by_handle[key].add(stable)
    identities = set()
    for key, stable in keys:
        candidates = ids_by_handle[key]
        if not stable and len(candidates) == 1:
            stable = next(iter(candidates))
        identities.add(("platform_id", stable) if stable else key)
    return len(identities)


def sample_identity_keys(rows):
    """Prefer the stored platform ID; otherwise use the existing identity rule."""
    rows = list(rows)
    ids_by_handle = defaultdict(set)
    keys = []
    for profile_id, platform, handle, external_id in rows:
        key = influencer_identity_key(influencer_id=profile_id, platform=platform, handle=handle)
        identifier = str(external_id or "").strip()
        stable = (identifier if str(platform).lower() == "tiktok" and identifier.isascii()
                  and identifier.isdecimal() and identifier.lstrip("0") else None)
        keys.append((key, stable))
        if stable:
            ids_by_handle[key].add(stable)
    identities = []
    for key, stable in keys:
        candidates = ids_by_handle[key]
        if not stable and len(candidates) == 1:
            stable = next(iter(candidates))
        identities.append(("platform_id", stable) if stable else key)
    return identities


def application_token(task, kind, value):
    import hashlib
    import hmac
    from django.conf import settings

    scope = f"outreach:{task.tenant_id}:{task.store_id}:{task.external_product_id}"
    return hmac.new(settings.SECRET_KEY.encode(), f"{scope}:{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def pending_union(task, snapshot, rows):
    from .models import normalize_tiktok_username

    if not snapshot or snapshot.get("key") != application_token(task, "version", 1):
        return None
    rows = list(rows)
    keys = sample_identity_keys(row[:4] for row in rows)
    pending = set(snapshot["people"])
    orders, handles = defaultdict(set), defaultdict(set)
    for key, (_, _, handle, _, order) in zip(keys, rows):
        for kind, value, index in (("order", order, orders), ("handle", normalize_tiktok_username(handle), handles)):
            if value:
                token = application_token(task, kind, value)
                index[key].update(snapshot[kind].get(token, []))
    # An exact sample order is stronger evidence than a possibly recycled username.
    matches = [orders[key] or handles[key] for key in set(keys)]
    if any(len(ids) > 1 for ids in matches):
        return {"complete": False, "end": snapshot["end"]}
    linked = {next(iter(ids)) for ids in matches if ids}
    overlap = len(pending & linked)
    return {"pending": len(pending), "overlap": overlap, "end": snapshot["end"],
            "people": len(pending) + len(set(keys)) - overlap, "complete": snapshot["complete"]}


def daily_applications(task, visible_samples=None):
    """Read the private report only for the current task, store and cycle."""
    import json
    from pathlib import Path
    from zoneinfo import ZoneInfo

    if task.is_deleted or not task.started_at:
        return None
    completed = task.status in ("completed","paused","cancelled")
    stop = task.finalized_at
    if task.status == "paused":
        from apps.audit.models import OperationLog
        stop=OperationLog.objects.filter(tenant_id=task.tenant_id,module="influencers",
            object_type="outreach_task",object_id=str(task.pk),action="outreach_status",
            after_data__status="paused",created_at__gte=task.started_at,created_at__lte=timezone.now()
        ).order_by("-created_at").values_list("created_at",flat=True).first()
    if bool(stop) != completed or not (completed or task.status == "in_progress"):
        return None
    path = Path(__file__).with_name("daily_applications.json")
    try:
        row = json.loads(path.read_bytes()).get(f"{task.tenant_id}:{task.pk}")
    except (OSError, ValueError):
        return None
    if not row or row["product"] != task.external_product_id or row["shop"] != task.store.code:
        return None
    if row["no"] != task.task_no or row["start"] != str(task.started_at.astimezone(ZoneInfo("Asia/Shanghai"))):
        return None
    report = row.get("report")
    if not isinstance(report, dict) or not report.get("end"):
        return None
    if not completed:
        if report.get("finalized"):
            return None
        if visible_samples is not None:
            rows = visible_samples.order_by().values_list(
                "influencer_id", "influencer__platform", "influencer__handle",
                "influencer__profile__external_influencer_id", "sample_order_no")
            return {**report, "combined": pending_union(task, row.get("pending"), rows)}
        return report
    end = str(stop.astimezone(ZoneInfo("Asia/Shanghai")))[:19]
    if (stop < task.started_at or report["end"] > end
            or report.get("finalized") not in (None, stop.isoformat())):
        return None
    return {**report, "awaiting_final": not (report.get("finalized") and report["end"] == end and (report.get("complete") or report.get("final_sync_status")==task.status))}


def pending_summary(snapshots, start, end):
    creators, dates = set(), {}
    for snapshot in snapshots:
        ids = {row[1] for row in snapshot.applications}
        dates[snapshot.business_date] = len(ids)
        creators.update(ids)
    return {
        "pending_start": _local_date(start),
        "pending_lines": "\n".join(f"{day}  {dates[day]:6} 人" for day in sorted(dates, reverse=True)),
        "pending_unique": len(creators) if dates else None,
        "pending_days": len(dates),
        "pending_expected_days": (_local_date(end) - _local_date(start)).days + 1,
    }


def outreach_core_detail(task, *, user):
    start = _start(task)
    pending_start = _start(task, pending_daily=True)
    if task.is_deleted or task.status == OutreachTask.Status.CANCELLED:
        return None
    scope = {"tenant_id": task.tenant_id, "task_id": task.pk, "store_id": task.store_id,
             "product_id": task.external_product_id, "cycle_started_at": start}
    cutoff = timezone.now()
    samples = SampleFulfillment.objects.filter(
        tenant_id=task.tenant_id, outreach_task_id=task.pk, store_id=task.store_id,
        is_deleted=False,
    ).exclude(status=SampleFulfillment.Status.CANCELLED)
    visible_samples = filter_queryset(user, samples, "influencers.outreach.view")
    approved = count_system_sample_creators(visible_samples.order_by().values_list(
        "influencer_id", "influencer__platform", "influencer__handle", "influencer__profile__external_influencer_id",
    ).distinct())
    pending = None
    summary = {}
    send = None
    if pending_start:
        end = min(task.finalized_at or cutoff, cutoff)
        snapshots = OutreachCycleSnapshot.objects.filter(
            **{**scope, "cycle_started_at": pending_start}, kind="pending_day", captured_at__gte=pending_start,
            captured_at__lte=end,
        ).only("business_date", "captured_at", "applications").order_by("-business_date", "-captured_at").iterator()
        pending = next(snapshots, None)
        if pending:
            from itertools import chain
            summary = pending_summary(chain([pending], snapshots), pending_start, end)
    if start:
        coverage_end = task.finalized_at or (pending.captured_at if pending else None)
        if coverage_end:
            send = OutreachCycleSentEvidence.objects.filter(**scope, coverage_ends_at=coverage_end).first()
    invited = len(set(send.creator_digests)) if send else None
    # A pending observation is not the independently verified population of applicants.
    rate = (
        _percent(approved, invited)
        if task.status == OutreachTask.Status.COMPLETED and invited and approved <= invited
        else None
    )
    return {
        "sent": invited,
        "daily_applications": daily_applications(task, visible_samples),
        **summary,
        "pending_review": len({row[1] for row in pending.applications}) if pending else None,
        "pending_date": pending.business_date if pending else None,
        "pending_is_today": bool(pending and pending.business_date == _local_date(cutoff)),
        "total": approved, "approved": approved,
        "conversion_rate": f"{rate:.2f}%" if rate is not None else None,
    }
