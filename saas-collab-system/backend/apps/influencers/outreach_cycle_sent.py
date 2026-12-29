import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from django.db import transaction
from django.utils import timezone

from .models import OutreachCycleSentEvidence, OutreachTask
from .outreach_cycle_storage import _scope, _start, completed_window
from .scopes import filter_queryset


CHANNELS = {"target_invitation", "affiliate_im", "offline"}
MAX_EVENTS = 10000


@dataclass(frozen=True)
class SentEvidence:
    end: datetime
    channels: tuple
    creator_digests: tuple
    digest: str


def _instant(value):
    if not isinstance(value, str):
        raise ValueError("An ISO 8601 timestamp with timezone is required")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid evidence timestamp") from None
    if timezone.is_naive(stamp):
        raise ValueError("An ISO 8601 timestamp with timezone is required")
    return stamp


def parse_sent_evidence(document, *, scope, started_at, cutoff):
    """Validate a complete, operator-attested send ledger for one cycle cutoff."""
    required = {"version", "tenant_id", "task_id", "store_id", "product_id", "starts_at",
                "ends_at", "channels", "complete", "events"}
    if not isinstance(document, dict) or set(document) != required:
        raise ValueError("Invalid sent evidence document")
    if type(document["version"]) is not int or document["version"] != 1 or document["complete"] is not True:
        raise ValueError("The report must explicitly attest complete coverage")
    for key in ("tenant_id", "task_id", "store_id", "product_id"):
        if type(document[key]) is not type(getattr(scope, key)) or document[key] != getattr(scope, key):
            raise ValueError("Sent evidence does not match this task, store and product")
    end = _instant(document["ends_at"])
    if started_at is None or _instant(document["starts_at"]) != started_at or not started_at < end <= cutoff:
        raise ValueError("Sent evidence does not match the observation window")
    channels = document["channels"]
    if (not isinstance(channels, list) or not channels or len(channels) > len(CHANNELS)
            or any(not isinstance(c, str) or c not in CHANNELS for c in channels) or len(set(channels)) != len(channels)):
        raise ValueError("Invalid or missing source channels")
    events = document["events"]
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise ValueError("Invalid or oversized event roster")
    seen = {}
    recipients = set()
    for row in events:
        if not isinstance(row, dict) or set(row) != {"event_id", "creator_open_id", "sent_at", "channel", "outcome"}:
            raise ValueError("Invalid sent event")
        for key in ("event_id", "creator_open_id"):
            value = row[key]
            if not isinstance(value, str) or not value or value != value.strip() or len(value) > 160:
                raise ValueError("Missing or invalid event identity")
        sent_at, channel = _instant(row["sent_at"]), row["channel"]
        if not started_at <= sent_at < end or channel not in channels or row["outcome"] not in ("sent", "failed"):
            raise ValueError("Event outside verified scope")
        identity = (channel, row["event_id"])
        if seen.setdefault(identity, row) != row:
            raise ValueError("Conflicting duplicate event")
        if row["outcome"] == "sent":
            recipients.add(sha256(row["creator_open_id"].encode("utf-8")).hexdigest())
    digest = sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return SentEvidence(end, tuple(sorted(channels)), tuple(sorted(recipients)), digest)


@transaction.atomic
def record_sent_evidence(*, task, actor, document, commit=False, use_completed_window=False):
    if not actor.is_active or actor.tenant_id != task.tenant_id:
        raise ValueError("Actor is outside task scope")
    task = filter_queryset(
        actor, OutreachTask.objects.select_for_update().filter(pk=task.pk, tenant_id=actor.tenant_id, is_deleted=False),
        "influencers.outreach.manage",
    ).first()
    if task is None or task.store.platform.platform_type != "tiktok" or not task.external_product_id:
        raise ValueError("No eligible TikTok task in actor scope")
    scope = _scope(task)
    now = timezone.now()
    if use_completed_window:
        window = completed_window(task, now)
        if window is None:
            raise ValueError("Completed task must have a valid start and completion time")
        started_at, cutoff, _ = window
    else:
        started_at = _start(task)
        cutoff = min(task.finalized_at, now) if task.finalized_at else now
    result = parse_sent_evidence(document, scope=scope, started_at=started_at, cutoff=cutoff)
    if use_completed_window and result.end != cutoff:
        raise ValueError("Sent evidence must cover through the task completion time")
    if not commit:
        return result, False
    row, created = OutreachCycleSentEvidence.objects.get_or_create(
        tenant_id=scope.tenant_id, task=task, store_id=scope.store_id, product_id=scope.product_id,
        cycle_started_at=started_at, coverage_ends_at=result.end,
        defaults={"imported_by": actor, "source_channels": list(result.channels),
                  "creator_digests": list(result.creator_digests), "evidence_digest": result.digest},
    )
    if row.evidence_digest != result.digest:
        raise ValueError("Existing evidence for this cutoff differs; no evidence was overwritten")
    return result, created
