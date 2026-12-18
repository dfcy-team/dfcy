from django.db.models import Case, CharField, F, OuterRef, Prefetch, Q, Subquery, When

from .models import TikTokCreatorProfileSnapshot, normalize_tiktok_username
from .scopes import COUNTRY_NAMES, has_all_scope


def with_verified_market(queryset, *, viewer=None):
    if viewer is not None and has_all_scope(viewer, "influencers.view"):
        queryset = queryset.prefetch_related(Prefetch(
            "tiktok_creator_snapshots", to_attr="_display_snapshots",
            queryset=TikTokCreatorProfileSnapshot.objects.filter(
                tenant_id=viewer.tenant_id, identity_status="matched",
            ).order_by("-fetched_at", "-pk"),
        ))
    latest = TikTokCreatorProfileSnapshot.objects.filter(
        tenant_id=OuterRef("tenant_id"), influencer_id=OuterRef("pk"),
        external_influencer_id=OuterRef("profile__external_influencer_id"),
    ).order_by("-fetched_at", "-pk").annotate(
        verified_region=Case(
            When(
                identity_status=TikTokCreatorProfileSnapshot.IdentityStatus.MATCHED,
                username__iexact=OuterRef("handle"),
                selection_region__in=tuple(COUNTRY_NAMES),
                then="selection_region",
            ),
            output_field=CharField(),
        ),
    )
    return queryset.annotate(_verified_market=Case(
        When(
            platform__iexact="tiktok", profile__tenant_id=F("tenant_id"),
            then=Subquery(latest.values("verified_region")[:1]),
        ),
        output_field=CharField(),
    ))


def apply_verified_counts(instance, data):
    """Overlay only read responses, never mutate the editable profile or its history."""
    from django.utils.dateparse import parse_datetime
    from .creator_api_snapshot import snapshot_metrics

    profile = data.get("profile")
    region = getattr(instance, "_verified_market", None)
    handle = normalize_tiktok_username(instance.handle)
    if not profile or not region or not handle or not str(profile.get("external_influencer_id") or "").isdigit():
        return
    followers = None
    latest = {}
    nickname = data.get("account_nickname")
    use_api_name = "account_nickname" in data and (
        not (nickname or "").strip() or normalize_tiktok_username(nickname) == handle
    )
    for snapshot in getattr(instance, "_display_snapshots", ()):
        if (snapshot.tenant_id != instance.tenant_id or snapshot.influencer_id != instance.pk
                or snapshot.external_influencer_id != profile["external_influencer_id"]
                or snapshot.selection_region != region or normalize_tiktok_username(snapshot.username) != handle):
            continue
        if followers is None and snapshot.follower_count is not None:
            followers = snapshot.follower_count
            data["follower_count"] = followers
        if use_api_name and snapshot.nickname.strip():
            data["account_nickname"] = snapshot.nickname.strip()
            use_api_name = False
        metrics = snapshot_metrics(snapshot, instance.profile.historical_performance)
        for field, target in (("avg_ec_video_view_count", "average_video_views"),
                              ("avg_ec_live_uv", "average_live_views")):
            if field not in metrics:
                continue
            try:
                observed = parse_datetime(str(metrics["metric_observed_at"].get(field, "")))
            except ValueError:
                continue
            if observed and observed.tzinfo and (field not in latest or observed > latest[field]):
                latest[field] = observed
                profile[target] = metrics[field]


def filter_display_market(queryset, value, tenant_id):
    aliases = (value,)
    for code, names in COUNTRY_NAMES.items():
        if value.casefold() in {item.casefold() for item in (code, *names)}:
            aliases = (code, *names)
            break
    legacy = Q()
    for alias in aliases:
        legacy |= Q(profile__market__iexact=alias)
    return queryset.filter(
        Q(_verified_market=aliases[0])
        | (Q(_verified_market__isnull=True, profile__tenant_id=tenant_id) & legacy),
    )


def market_label(region):
    return COUNTRY_NAMES[region][0]
