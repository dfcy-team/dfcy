"""Bounded, per-store API metrics kept separate from business performance."""

import re
from urllib.parse import urlsplit

from django.utils.dateparse import parse_datetime

from .models import normalize_tiktok_username


NAMESPACE = "tiktok_creator_api_snapshots"
FIELDS = ("avatar_url", "category_ids", "avg_ec_video_view_count", "avg_ec_live_uv", "gmv")


def _count(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _avatar(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        trusted = any(host == domain or host.endswith("." + domain)
                      for domain in ("tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com"))
        if url.scheme == "https" and trusted and not url.username and not url.password and url.port in (None, 443):
            return value
    except ValueError:
        pass
    return None


def observed_metrics(row):
    """Return only valid fields actually provided by the API; zero is a value."""
    avatar = row.get("avatar")
    gmv = row.get("gmv")
    amount = gmv.get("amount") if isinstance(gmv, dict) else None
    currency = gmv.get("currency") if isinstance(gmv, dict) else None
    categories = row.get("category_ids")
    result = {
        "avatar_url": _avatar(avatar.get("url") if isinstance(avatar, dict) else row.get("avatar_url")),
        "avg_ec_video_view_count": _count(row.get("avg_ec_video_view_count")),
        "avg_ec_live_uv": _count(row.get("avg_ec_live_uv")),
        "gmv": {"amount": amount, "currency": currency}
        if isinstance(amount, str) and re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,12})?", amount)
        and isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) else None,
    }
    if isinstance(categories, list) and len(categories) <= 50:
        normalized = [str(item) for item in categories if type(item) in (str, int)]
        if len(normalized) == len(categories) and all(re.fullmatch(r"[0-9]{1,32}", item) for item in normalized):
            result["category_ids"] = list(dict.fromkeys(normalized))
    return {key: value for key, value in result.items() if value is not None}


def _same_identity(record, snapshot):
    return (isinstance(record, dict) and record.get("snapshot_id") == snapshot.pk
            and record.get("external_influencer_id") == snapshot.external_influencer_id
            and normalize_tiktok_username(record.get("username")) == normalize_tiktok_username(snapshot.username)
            and record.get("selection_region") == snapshot.selection_region)


def update_snapshot_metrics(profile, snapshot, observations):
    """Call while holding the profile and snapshot transaction; do not touch other history keys."""
    if not isinstance(profile.historical_performance, dict):
        return None
    history = dict(profile.historical_performance)
    if NAMESPACE in history and not isinstance(history[NAMESPACE], dict):
        return None
    records = dict(history.get(NAMESPACE) or {})
    key = str(snapshot.store_id)
    previous = records.get(key)
    values, timestamps = {}, {}
    if _same_identity(previous, snapshot):
        values = observed_metrics(previous.get("metrics") or {})
        timestamps = {k: v for k, v in (previous.get("metric_observed_at") or {}).items() if k in values}
    for row, observed_at in sorted(observations, key=lambda item: item[1]):
        for field, value in observed_metrics(row).items():
            try:
                old = parse_datetime(str(timestamps.get(field, "")))
            except ValueError:
                old = None
            if old is not None and old.tzinfo is not None and old > observed_at:
                continue
            values[field] = value
            timestamps[field] = observed_at.isoformat()
    if not values:
        return None
    record = {
        "snapshot_id": snapshot.pk, "external_influencer_id": snapshot.external_influencer_id,
        "username": snapshot.username, "selection_region": snapshot.selection_region,
        "fetched_at": snapshot.fetched_at.isoformat(), "metrics": values, "metric_observed_at": timestamps,
    }
    records[key] = record
    history[NAMESPACE] = records
    profile.historical_performance = history
    profile.save(update_fields=["historical_performance", "updated_at"])
    return record


def snapshot_metrics(snapshot, history):
    records = history.get(NAMESPACE) if isinstance(history, dict) else None
    record = records.get(str(snapshot.store_id)) if isinstance(records, dict) else None
    if (snapshot.identity_status != "matched" or not _same_identity(record, snapshot)
            or record.get("fetched_at") != snapshot.fetched_at.isoformat()):
        return {}
    return {
        **observed_metrics(record.get("metrics") or {}),
        "metric_observed_at": {k: v for k, v in (record.get("metric_observed_at") or {}).items() if k in FIELDS},
    }
