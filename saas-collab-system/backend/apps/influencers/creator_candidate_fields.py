"""Bounded, display-only projection of TikTok marketplace search results."""

import re
from urllib.parse import urlsplit


def _count(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _avatar(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        allowed = any(host == domain or host.endswith("." + domain)
                      for domain in ("tiktokcdn.com", "tiktokcdn-us.com"))
        if url.scheme == "https" and allowed and not url.username and not url.password and url.port in (None, 443):
            return value
    except ValueError:
        pass
    return None


def creator_candidate_metrics(row):
    avatar = row.get("avatar")
    gmv = row.get("gmv")
    amount = gmv.get("amount") if isinstance(gmv, dict) else None
    currency = gmv.get("currency") if isinstance(gmv, dict) else None
    categories = row.get("category_ids")
    return {
        "avatar_url": _avatar(avatar.get("url") if isinstance(avatar, dict) else row.get("avatar_url")),
        "category_ids": [item for item in categories[:50] if isinstance(item, str)
                         and re.fullmatch(r"[0-9]{1,32}", item)] if isinstance(categories, list) else [],
        "avg_ec_video_view_count": _count(row.get("avg_ec_video_view_count")),
        "avg_ec_live_uv": _count(row.get("avg_ec_live_uv")),
        "gmv": {"amount": amount, "currency": currency}
        if isinstance(amount, str) and re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,12})?", amount)
        and isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) else None,
    }


def read_creator_candidates(runs, *, influencer_id=None):
    from apps.integrations.models import CollectionUnitReceipt

    receipts = CollectionUnitReceipt.objects.filter(
        sync_run__in=runs, result__identity_status="candidate",
    )
    if influencer_id is not None:
        receipts = receipts.filter(unit_key=f"creator_profile:{influencer_id}")
    rows = receipts.order_by("-pk").values_list("pk", "sync_run_id", "result")[:100 if influencer_id is None else 10]
    return [
        {"id": pk, "run_id": run_id, "username": str(candidate["username"])[:255],
         "selection_region": str(candidate.get("selection_region") or "")[:8],
         **creator_candidate_metrics(candidate)}
        for pk, run_id, result in rows
        if isinstance(candidate := result.get("candidate"), dict) and candidate.get("username")
    ]
