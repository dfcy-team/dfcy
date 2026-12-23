"""Read-only building blocks for a market-scoped creator backfill."""
from dataclasses import dataclass, field
from datetime import timedelta

from django.db.models import CharField, Count, Exists, OuterRef, Q, Value
from django.db.models.functions import Cast, Concat, Lower, Mod, Trim
from django.utils import timezone

from .models import InfluencerProfile, TikTokCreatorProfileSnapshot, TikTokShopVideo, normalize_tiktok_username


MARKETS = {
    "MY": ("my", "malaysia", "\u9a6c\u6765\u897f\u4e9a"),
    "TH": ("th", "thailand", "\u6cf0\u56fd"),
    "PH": ("ph", "philippines", "\u83f2\u5f8b\u5bbe"),
}
PAIRED_CREATOR_SOURCE = "/analytics/202605/shop_videos/performance"
REFRESH_MIN_AGE = timedelta(days=7)


def refresh_cursor_key(store_id, market, shard_count, shard_index):
    return f"creator-refresh-v1:{store_id}:{market}:{shard_count}:{shard_index}"


def _refresh_window(job, market, count, index, now):
    from django.utils.dateparse import parse_datetime
    from apps.integrations.models import SyncCursor

    key = refresh_cursor_key(job.store_authorization.store_id, market, count, index)
    state = SyncCursor.objects.filter(tenant_id=job.tenant_id, sync_job_id=job.pk,
                                      cursor_key=key).values_list("detail_state", flat=True).first()
    if not isinstance(state, dict):
        return None
    ids = state.get("ids")
    try:
        since = parse_datetime(str(state.get("since", "")))
    except ValueError:
        return None
    if (not since or timezone.is_naive(since) or not now - timedelta(days=90) < since <= now
            or not isinstance(ids, list) or not 0 < len(ids) <= 10000
            or any(type(pk) is not int or pk <= 0 for pk in ids)):
        return None
    return since, ids


def plan_market_rotation(*, tenant_id, market, after=0, limit=10, shard_count=1, shard_index=0,
                         verified_store_id=None, priority_job=None, exclude_ids=(), missing_id_first=False,
                         legacy_metrics=False, refresh_only=False):
    """Return a bounded batch; the caller advances the checkpoint after processing."""
    if type(tenant_id) is not int or tenant_id < 1 or market not in MARKETS:
        raise ValueError("invalid_creator_rotation_scope")
    if (legacy_metrics or refresh_only) and (missing_id_first or verified_store_id is not None or priority_job is None):
        raise ValueError("invalid_creator_metric_rotation")
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid_creator_rotation_bounds")
    if (type(shard_count) is not int or type(shard_index) is not int
            or not 1 <= shard_count <= 10 or not 0 <= shard_index < shard_count):
        raise ValueError("invalid_creator_rotation_shard")
    now = timezone.now()
    window = None
    if refresh_only:
        if priority_job.tenant_id != tenant_id or not priority_job.store_authorization_id:
            raise ValueError("invalid_creator_priority_job")
        window = _refresh_window(priority_job, market, shard_count, shard_index, now)
        if not window:
            return []
    matched = TikTokCreatorProfileSnapshot.objects.filter(
        tenant_id=tenant_id, influencer_id=OuterRef("influencer_id"), identity_status="matched",
        fetched_at__gte=window[0] if window else now - REFRESH_MIN_AGE,
    )
    if verified_store_id is not None:
        matched = matched.filter(store_id=verified_store_id)
    duplicate_ids = InfluencerProfile.objects.filter(tenant_id=tenant_id).exclude(
        external_influencer_id="",
    ).order_by().values("external_influencer_id").annotate(owners=Count("pk")).filter(
        owners__gt=1,
    ).values("external_influencer_id")
    if window:
        # Avoid a dependent GROUP BY per roster member on MySQL.
        duplicate_ids = list(duplicate_ids.values_list("external_influencer_id", flat=True))
    candidates = InfluencerProfile.objects.filter(
        tenant_id=tenant_id, is_active=True, influencer_id__gt=after, influencer__tenant_id=tenant_id,
        influencer__is_deleted=False, influencer__platform__iexact="tiktok",
    ).annotate(
        rotation_market=Lower(Trim("market")), rotation_handle=Trim("influencer__handle"),
    ).filter(
        ~Exists(matched), rotation_market__in=MARKETS[market],
    ).exclude(external_influencer_id__in=duplicate_ids)
    if missing_id_first:
        if priority_job is None or verified_store_id is not None:
            raise ValueError("invalid_missing_creator_rotation")
        candidates = candidates.annotate(history_name=Trim("influencer__name")).filter(
            Q(rotation_handle__regex=r"^[a-zA-Z0-9._-]{1,255}$")
            | Q(rotation_handle="", history_name__regex=r"^@?[a-zA-Z0-9._-]{1,255}$"),
            external_influencer_id="", influencer__status="active",
        )
    else:
        candidates = candidates.exclude(rotation_handle__in=("", "@")).filter(
            external_influencer_id__regex=r"^[1-9][0-9]{0,19}$")
    if shard_count > 1:
        candidates = candidates.annotate(rotation_shard=Mod("influencer_id", shard_count)).filter(
            rotation_shard=shard_index,
        )
    if priority_job is not None:
        from apps.integrations.models import CollectionUnitReceipt

        if priority_job.tenant_id != tenant_id or not priority_job.store_authorization_id:
            raise ValueError("invalid_creator_priority_job")
        evidence = TikTokShopVideo.objects.filter(
            tenant_id=tenant_id, store_id=priority_job.store_authorization.store_id,
            source_api=PAIRED_CREATOR_SOURCE, video_type__in=("creator", "unknown"),
            last_seen_at__gte=timezone.now() - timedelta(days=90),
            creator_username_normalized=Lower(OuterRef("rotation_handle")),
        ).exclude(creator_open_id="")
        recent = CollectionUnitReceipt.objects.filter(
            sync_run__sync_job_id=priority_job.pk, sync_run__tenant_id=tenant_id,
            created_at__gte=timezone.now() - timedelta(days=7),
            unit_key=Concat(Value("creator_profile:"), Cast(OuterRef("influencer_id"), CharField())),
        )
        if missing_id_first:
            recent = recent.exclude(result__reason="rotation_candidate_no_longer_eligible")
        pending_search = recent.filter(result__reason="handle_only_unverified",
                                       result__candidate__selection_region__iexact=market)
        store_id = priority_job.store_authorization.store_id
        pending_search = pending_search.filter(
            Q(result__candidate_store_id=store_id)
            | Q(result__candidate_store_id__isnull=True,
                sync_run__masked_log__runtime_budget__resolved_scope__collection_plan__rotation__store_id=store_id)
        )
        if legacy_metrics or refresh_only:
            from .creator_api_snapshot import NAMESPACE

            # An old match selects a lookup, never authorizes an identity write.
            old_match = TikTokCreatorProfileSnapshot.objects.filter(
                tenant_id=tenant_id, influencer_id=OuterRef("influencer_id"), identity_status="matched",
                selection_region=market, external_influencer_id=OuterRef("external_influencer_id"),
                username=OuterRef("rotation_handle"),
            )
            if window:
                # Search hits must come back through the detail step. Other
                # outcomes finish this pass; normal weekly rotation stays intact.
                attempts = CollectionUnitReceipt.objects.filter(
                    sync_run__sync_job_id=priority_job.pk, sync_run__tenant_id=tenant_id,
                    created_at__gte=window[0],
                ).order_by("pk").values_list("unit_key", "result__reason")
                seen, finished = set(), set()
                for key, reason in attempts:
                    if key in seen or reason != "handle_only_unverified":
                        finished.add(key)
                    seen.add(key)
                selected = [pk for pk in window[1] if f"creator_profile:{pk}" not in finished]
                if after and limit == 1:
                    selected = [after + 1] if after + 1 in selected else []
                if not selected:
                    return []
                return list(candidates.filter(Exists(old_match), influencer_id__in=selected)
                            .exclude(influencer_id__in=exclude_ids).order_by("influencer_id")
                            .values_list("influencer_id", flat=True)[:limit])
            # Read this job's bounded receipt window once, not per profile.
            receipts = CollectionUnitReceipt.objects.filter(
                sync_run__sync_job_id=priority_job.pk, sync_run__tenant_id=tenant_id,
                created_at__gte=timezone.now() - REFRESH_MIN_AGE,
            ).order_by().values_list("unit_key", flat=True)
            attempted = set()
            for key in receipts:
                kind, _, unit = key.partition(":")
                if kind == "creator_profile" and unit.isascii() and unit.isdigit() and len(unit) <= 20:
                    attempted.add(int(unit))
            # Pending Open IDs continue through the regular evidence lane.
            candidates = candidates.exclude(historical_performance__has_key=NAMESPACE).filter(
                Exists(old_match),
            ).exclude(influencer_id__in=attempted)
        elif missing_id_first:
            candidates = candidates.annotate(has_candidate=Exists(pending_search)).filter(
                (~Exists(recent) | Q(has_candidate=True)),
                ~Exists(recent.exclude(result__reason="handle_only_unverified")),
            )
        else:
            candidates = candidates.filter(
                (Exists(evidence) | Exists(pending_search)),
                ~Exists(recent.exclude(result__reason="handle_only_unverified")),
            )
    if verified_store_id is not None:
        if type(verified_store_id) is not int or verified_store_id <= 0:
            raise ValueError("invalid_creator_rotation_store")
        evidence = TikTokShopVideo.objects.filter(
            tenant_id=tenant_id, store_id=verified_store_id, video_type=TikTokShopVideo.VideoType.CREATOR,
            source_api=PAIRED_CREATOR_SOURCE,
        ).exclude(creator_open_id="").exclude(creator_id="").order_by().values("creator_id")
        candidates = candidates.filter(external_influencer_id__in=evidence)
    return list(candidates.exclude(influencer_id__in=exclude_ids)
                .order_by(*(["-has_candidate"] if missing_id_first else []), "influencer_id")
                .values_list("influencer_id", flat=True)[:limit])


@dataclass
class CreatorSearchEvidence:
    """Accumulates exact account candidates, without authorizing a profile write."""
    handle: str
    token: str = ""
    search_key: str = ""
    done: bool = False
    _seen_tokens: set = field(default_factory=set, init=False, repr=False)
    _matches: dict = field(default_factory=dict, init=False, repr=False)

    def accept(self, data):
        if self.done or not isinstance(data, dict):
            raise ValueError("invalid_creator_search_page")
        rows = data.get("creators")
        token = data.get("next_page_token")
        key = data.get("search_key") or self.search_key
        if (not isinstance(rows, list) or not isinstance(token, str) or len(token) > 4096
                or not isinstance(key, str) or len(key) > 4096
                or (self.search_key and key != self.search_key)
                or (token and (not rows or token in self._seen_tokens))):
            raise ValueError("incomplete_creator_search_page")
        expected = normalize_tiktok_username(self.handle)
        if not expected:
            raise ValueError("invalid_creator_search_handle")
        matches = self._matches.copy()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid_creator_search_row")
            if normalize_tiktok_username(row.get("username")) != expected:
                continue
            identifier = row.get("creator_open_id")
            if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 255:
                raise ValueError("creator_search_identity_missing")
            region = row.get("selection_region")
            if not isinstance(region, str) or not region.strip():
                raise ValueError("creator_search_market_missing")
            identity = (expected, region.strip().upper())
            if identifier in matches and matches[identifier] != identity:
                raise ValueError("creator_search_identity_changed")
            matches[identifier] = identity
        self._matches = matches
        if token:
            self._seen_tokens.add(token)
        self.token = token
        self.search_key = key
        self.done = not token

    @property
    def status(self):
        if not self.done:
            return "incomplete"
        if not self._matches:
            return "not_found"
        return "candidate" if len(self._matches) == 1 else "conflict"
