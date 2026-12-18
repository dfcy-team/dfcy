from collections import defaultdict

from .models import OutreachTask, SampleFulfillment, influencer_identity_key
from .scopes import filter_queryset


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


def count_system_sample_creators(rows):
    return len(set(sample_identity_keys(rows)))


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

    completed = task.status == OutreachTask.Status.COMPLETED
    if (task.is_deleted or not task.started_at or bool(task.finalized_at) != completed
            or not (completed or task.status == OutreachTask.Status.IN_PROGRESS)):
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
    end = str(task.finalized_at.astimezone(ZoneInfo("Asia/Shanghai")))[:19]
    if (task.finalized_at < task.started_at or report["end"] > end
            or report.get("finalized") not in (None, task.finalized_at.isoformat())):
        return None
    return {**report, "awaiting_final": not (report.get("finalized") and report["end"] == end and report.get("complete"))}


def outreach_core(user, task):
    samples = SampleFulfillment.objects.filter(
        tenant_id=task.tenant_id, outreach_task_id=task.pk, store_id=task.store_id,
        is_deleted=False,
    ).exclude(status=SampleFulfillment.Status.CANCELLED)
    visible_samples = filter_queryset(user, samples, "influencers.outreach.view")
    approved = count_system_sample_creators(visible_samples.order_by().values_list(
        "influencer_id", "influencer__platform", "influencer__handle", "influencer__profile__external_influencer_id",
    ).distinct())
    from .outreach_sends import send_counts

    return {"approved": approved, "total": approved, "daily_applications": daily_applications(task, visible_samples),
            "send_counts": send_counts(task)}
