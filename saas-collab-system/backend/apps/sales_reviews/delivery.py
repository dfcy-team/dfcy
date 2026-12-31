"""Delivery switches are preferences. A preview never becomes a delivery job."""
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from .models import ReviewDefaults, ReviewPolicy, ReviewEvent

CHANNELS = ("manual", "auto", "alert", "timeout", "daily", "weekly")


def values(record, *, global_mode=False):
    data = record.delivery if record else {}
    return {key: data.get(key, {}).get("enabled", False if global_mode else None) for key in CHANNELS}


def effective(defaults, policy):
    base = values(defaults, global_mode=True)
    return {k: base[k] if v is None else v for k, v in values(policy).items()}


def change(record, payload, store, user):
    global_mode = isinstance(record, ReviewDefaults)
    if (not isinstance(payload, dict) or set(payload) != set(CHANNELS)
            or any(type(v) is not bool and (global_mode or v is not None) for v in payload.values())):
        raise ValidationError("外发开关必须完整，单店可选择继承。")
    before = values(record, global_mode=global_mode)
    changed = [key for key in CHANNELS if before[key] != payload[key]]
    if not changed:
        return False
    now = timezone.now().isoformat()
    for key in changed:
        # Even restoring an enabled parent starts a fresh eligibility window.
        record.delivery[key] = dict(enabled=payload[key], since=now)
    ReviewEvent.objects.create(store=store, actor=user, kind="config", status="saved",
        action="全局外发设置" if global_mode else "单店外发设置",
        data=dict(before=before, after=payload, changed=changed, version=record.version + 1))
    return True


def activation(defaults, policy, channel):
    local = policy.delivery.get(channel, {}) if policy else {}
    parent = defaults.delivery.get(channel, {}) if defaults else {}
    source = parent if local.get("enabled") is None else local
    if source.get("enabled") is not True or not source.get("since"):
        return None
    cutoff = parse_datetime(source["since"])
    if local.get("since"):
        cutoff = max(cutoff, parse_datetime(local["since"]))
    return cutoff


def current_activation(store, channel):
    defaults = ReviewDefaults.objects.filter(tenant_id=store.tenant_id).only("delivery").first()
    policy = ReviewPolicy.objects.filter(store=store).only("delivery").first()
    return activation(defaults, policy, channel)


def eligible_since(store, channel, review=None, *, start=None):
    """Fail closed for pre-upgrade records, backfills and pre-activation report periods."""
    cutoff = current_activation(store, channel)
    if not cutoff:
        return False
    if channel in ("daily", "weekly"):
        return start is not None and start >= cutoff
    if start is not None and start <= cutoff:
        return False
    return bool(review and review.store_id == store.pk and review.imported_history is False
                and not review.removed_at and review.first_seen_at and review.first_seen_at > cutoff
                and review.posted > cutoff)
