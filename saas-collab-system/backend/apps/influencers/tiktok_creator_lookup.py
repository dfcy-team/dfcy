"""Tenant-bound TikTok seller lookup with verified profile identity binding."""

import re
from datetime import timedelta

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.audit.services import write_operation_log
from apps.integrations.creator_video_capability import require_collection_capability
from apps.integrations.models import CollectionUnitReceipt, MarketplaceStoreAuthorization
from apps.integrations.production_settings import get_runtime_platform_config
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.integrations.tiktok_renewal_policy import binding_matches
from apps.permissions.services import check_user_permission
from apps.permissions.ui_p6_scopes import integration_values_allowed
from apps.tenants.models import Tenant

from .models import (
    Influencer, InfluencerProfile, TikTokCreatorProfileSnapshot, TikTokShopVideo,
    influencer_has_active_restriction, influencer_identity_queryset,
    is_valid_tiktok_username, normalize_tiktok_username,
)
from .scopes import allowed_countries
from .creator_api_snapshot import observed_metrics, snapshot_metrics, update_snapshot_metrics
from .tiktok_creator_rotation import MARKETS, PAIRED_CREATOR_SOURCE
from .username_rename import profile_uri_matches_creator, verified_rename_preview


def _snapshot_data(snapshot, history=None):
    return {
        "store_id": snapshot.store_id,
        "external_influencer_id": snapshot.external_influencer_id,
        "username": snapshot.username,
        "nickname": snapshot.nickname,
        "follower_count": snapshot.follower_count,
        "selection_region": snapshot.selection_region,
        "identity_status": snapshot.identity_status,
        "fetched_at": snapshot.fetched_at.isoformat(),
        **snapshot_metrics(snapshot, history),
    }


def creator_snapshots_for_influencer(*, tenant_id, influencer_id):
    history = InfluencerProfile.objects.filter(tenant_id=tenant_id, influencer_id=influencer_id).values_list(
        "historical_performance", flat=True,
    ).first()
    return [
        _snapshot_data(row, history)
        for row in TikTokCreatorProfileSnapshot.objects.filter(
            tenant_id=tenant_id, influencer_id=influencer_id,
        ).order_by("-fetched_at", "-pk")
    ]


def available_tiktok_lookup_stores(actor):
    if not check_user_permission(actor, "integrations.run_live_readonly"):
        return []
    bindings = get_runtime_platform_config("tiktok").get("creator_query_bindings") or []
    stores = []
    for authorization in MarketplaceStoreAuthorization.objects.select_related(
        "store", "integration_config"
    ).filter(tenant_id=actor.tenant_id, platform="tiktok", status="active"):
        if binding_matches(authorization, bindings) and integration_values_allowed(
            actor, "integrations.run_live_readonly", platform="tiktok",
            environment=authorization.integration_config.environment,
            regions=[authorization.region], config_id=authorization.integration_config_id,
            store_id=authorization.store_id,
        ):
            stores.append({"id": authorization.store_id, "code": authorization.store.code, "region": authorization.region})
    return stores


def verified_creator_open_id(*, tenant_id, store_id, creator_id, handle):
    handle = normalize_tiktok_username(handle)
    if not handle:
        return None
    # A nickname hit alone cannot link a shop-scoped Open ID to the archive ID.
    rows = TikTokShopVideo.objects.filter(
        tenant_id=tenant_id, store_id=store_id, video_type=TikTokShopVideo.VideoType.CREATOR,
        creator_id=creator_id, creator_username_normalized=handle, source_api=PAIRED_CREATOR_SOURCE,
    ).exclude(creator_open_id="")
    ids = list(rows.order_by().values_list("creator_open_id", flat=True).distinct()[:2])
    if len(ids) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{20,160}", ids[0]) or ids[0].isdecimal():
        return None
    conflict = TikTokShopVideo.objects.filter(
        tenant_id=tenant_id, store_id=store_id, creator_open_id=ids[0],
    ).exclude(creator_id__in=("", creator_id)).exists()
    return None if conflict else ids[0]


def video_candidate_open_id(*, tenant_id, store_id, handle):
    """Find an account candidate, not a binding to the archive's numeric ID."""
    handle = normalize_tiktok_username(handle)
    if not handle:
        return None
    videos = TikTokShopVideo.objects.filter(
        tenant_id=tenant_id, store_id=store_id, source_api=PAIRED_CREATOR_SOURCE,
        video_type__in=(TikTokShopVideo.VideoType.CREATOR, TikTokShopVideo.VideoType.UNKNOWN),
        last_seen_at__gte=timezone.now() - timedelta(days=90),
    ).exclude(creator_open_id="")
    ids = list(videos.filter(creator_username_normalized=handle)
               .order_by().values_list("creator_open_id", flat=True).distinct()[:2])
    if len(ids) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{20,160}", ids[0]) or ids[0].isdecimal():
        return None
    aliases = videos.filter(creator_open_id=ids[0]).exclude(creator_username_normalized__in=("", handle))
    return None if aliases.exists() else ids[0]


def cached_search_evidence(*, tenant_id, store_id, region, handle, influencer_id, job_id):
    if not job_id:
        return None
    receipt = CollectionUnitReceipt.objects.filter(
        sync_run__tenant_id=tenant_id, sync_run__sync_job_id=job_id,
        sync_run__sync_job__tenant_id=tenant_id, sync_run__sync_job__resource_type="creator_profile",
        sync_run__sync_job__store_authorization__store_id=store_id,
        unit_key=f"creator_profile:{influencer_id}", created_at__gte=timezone.now() - timedelta(days=7),
    ).select_related("sync_run").order_by("-pk").first()
    if receipt is None or receipt.result.get("reason") != "handle_only_unverified":
        return None
    frozen = (((receipt.sync_run.masked_log or {}).get("runtime_budget") or {}).get("resolved_scope") or {})
    rotation = ((frozen.get("collection_plan") or {}).get("rotation") or {})
    if receipt.result.get("candidate_store_id", rotation.get("store_id")) != store_id:
        return None
    candidate = receipt.result.get("candidate") or {}
    open_id = candidate.get("creator_open_id")
    if (normalize_tiktok_username(candidate.get("username")) != normalize_tiktok_username(handle)
            or str(candidate.get("selection_region") or "").upper() != region.upper()
            or not isinstance(open_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,160}", open_id)
            or open_id.isdecimal()):
        return None
    return candidate, receipt.created_at


def cached_search_open_id(**kwargs):
    evidence = cached_search_evidence(**kwargs)
    return evidence[0]["creator_open_id"] if evidence is not None else None


def _open_id_creator_lookup(client, *, open_id, region, handle, source):
    if not open_id:
        return None, None, None
    from apps.integrations.readonly_clients import ReadonlyConfigurationError

    try:
        creator = client.fetch_verified_marketplace_creator(open_id, version="202608")
    except ReadonlyConfigurationError as exc:
        return ({"status": "candidate", "reason": f"{source}_open_id_detail_rejected",
                 "candidate": {"detail_status": str(exc)[:120]}}, open_id, None)
    if (normalize_tiktok_username(creator.get("username")) != normalize_tiktok_username(handle)
            or str(creator.get("selection_region") or "").strip().upper() != region.upper()
            or ("creator_open_id" in creator and creator["creator_open_id"] != open_id)):
        return {"status": "candidate", "reason": f"{source}_open_id_detail_identity_conflict"}, open_id, None
    followers = creator.get("follower_count")
    if isinstance(followers, str) and re.fullmatch(r"[0-9]{1,19}", followers):
        followers = int(followers)
    if type(followers) is not int or not 0 <= followers <= 2**63 - 1:
        followers = None
    return ({"status": "candidate", "reason": f"{source}_open_id_detail_unverified",
             "candidate": {"username": str(creator["username"])[:255],
                           "nickname": str(creator.get("nickname") or "")[:160],
                           "selection_region": region.upper(), "creator_open_id": open_id,
                           "follower_count": followers}}, open_id, creator)


def _video_creator_lookup(client, *, tenant_id, store_id, region, handle):
    return _open_id_creator_lookup(
        client, open_id=video_candidate_open_id(tenant_id=tenant_id, store_id=store_id, handle=handle),
        region=region, handle=handle, source="video",
    )


def _guard_creator_tenant(tenant_id, stable):
    from django.db import connection
    if not stable or connection.vendor != "mysql" or connection.mysql_is_mariadb or connection.mysql_version < (8, 0, 1):
        Tenant.objects.select_for_update().get(pk=tenant_id)
        return
    if not connection.in_atomic_block:
        raise RuntimeError("Creator refresh requires an atomic transaction")
    sql, args = Tenant.objects.filter(pk=tenant_id).order_by().values_list("pk", flat=True).query.sql_with_params()
    with connection.cursor() as cursor:
        cursor.execute(sql + " FOR SHARE", args)
        if cursor.fetchone() is None:
            raise Tenant.DoesNotExist()


def refresh_known_creator(*, actor, influencer_id, store_id, region, candidate, observed_at, commit_receipt):
    """Reuse verified archive identity, never promote an Open ID to a numeric ID."""
    handle = normalize_tiktok_username(candidate.get("username"))
    markets = allowed_countries(actor, "influencers.manage")
    if (not handle or not is_valid_tiktok_username(handle)
            or candidate.get("selection_region") != region
            or not check_user_permission(actor, "influencers.manage")
            or (markets is not None and region not in markets)
            or not TikTokCreatorProfileSnapshot.objects.filter(
                tenant_id=actor.tenant_id, influencer_id=influencer_id, identity_status="matched").exists()):
        return None
    with transaction.atomic():
        tenant = actor.tenant_id
        Tenant.objects.select_for_update().get(pk=tenant)
        current = Influencer.objects.select_for_update().get(tenant_id=tenant, pk=influencer_id)
        profile = InfluencerProfile.objects.select_for_update().get(tenant_id=tenant, influencer=current)
        numeric = profile.external_influencer_id
        conflict = {"status": "candidate", "reason": "archive_identity_conflict"}
        if (current.is_deleted or current.status != "active" or current.platform.lower() != "tiktok"
                or not profile.is_active or not re.fullmatch(r"[1-9][0-9]{0,19}", numeric or "")
                or normalize_tiktok_username(current.handle) != handle
                or (profile.market or "").strip().lower() not in MARKETS.get(region, ())
                or influencer_has_active_restriction(current, for_update=True)
                or influencer_identity_queryset(current, for_update=True).exclude(pk=current.pk).exists()):
            return conflict
        if InfluencerProfile.objects.filter(tenant_id=tenant, external_influencer_id=numeric).exclude(
                influencer_id=influencer_id).exists():
            return {"status": "candidate", "reason": "external_id_conflict"}
        open_id = candidate.get("creator_open_id")
        if not isinstance(open_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,160}", open_id) or open_id.isdecimal():
            return None
        videos = TikTokShopVideo.objects.filter(tenant_id=tenant, store_id=store_id, creator_open_id=open_id)
        if videos.exclude(creator_id__in=("", numeric)).exists():
            return {"status": "candidate", "reason": "external_id_conflict"}
        snapshots = list(TikTokCreatorProfileSnapshot.objects.select_for_update().filter(
            tenant_id=tenant, influencer=current).order_by("-fetched_at"))
        if not snapshots or any(
                row.identity_status != "matched" or row.external_influencer_id != numeric
                or normalize_tiktok_username(row.username) != handle or row.selection_region != region
                for row in snapshots):
            return conflict
        if snapshots[0].fetched_at >= observed_at:
            return {"status": "candidate", "reason": "snapshot_already_current"}
        previous = next((row for row in snapshots if row.store_id == store_id), snapshots[0])
        followers = candidate.get("follower_count")
        if type(followers) is not int or not 0 <= followers <= 2**63 - 1:
            followers = None
        nickname = str(candidate.get("nickname") or "").strip()[:160]
        if followers is None and not nickname and not observed_metrics(candidate):
            return None
        snapshot, created = TikTokCreatorProfileSnapshot.objects.update_or_create(
            tenant_id=tenant, influencer=current, store_id=store_id,
            defaults=dict(fetched_by=actor, external_influencer_id=numeric, username=handle,
                          nickname=nickname or previous.nickname, selection_region=region,
                          follower_count=previous.follower_count if followers is None else followers,
                          fetched_at=observed_at, identity_status="matched"))
        metrics = update_snapshot_metrics(profile, snapshot, [(candidate, observed_at)])
        receipt = dict(created=int(created), updated=int(not created), skipped=0, identity_status="matched",
                       snapshot_id=snapshot.pk, identity_source="verified_archive_handle")
        if metrics:
            receipt.update(creator_api_metrics=metrics["metrics"], metric_observed_at=metrics["metric_observed_at"])
        write_operation_log(tenant=actor.tenant, user=actor, module="influencers", action="tiktok_creator_lookup",
                            object_type="influencer", object_id=current.pk,
                            after_data={"store_id": store_id, "identity_status": "matched",
                                        "identity_source": receipt["identity_source"]})
        commit_receipt(receipt)
        return {"status": "saved", "snapshot": _snapshot_data(snapshot, profile.historical_performance),
                "rename_preview": None}


def lookup_tiktok_creator(*, actor, influencer_id, store_id, commit_receipt=None, search_handle=False,
                         verified_version=None, lookup_job_id=None):
    if verified_version is not None and search_handle:
        raise ValidationError("Verified lookup does not accept nickname search.")
    influencer = Influencer.objects.filter(tenant_id=actor.tenant_id, pk=influencer_id, is_deleted=False).first()
    if influencer is None or str(influencer.platform).lower() != "tiktok":
        raise ValidationError("Only an existing TikTok influencer can be queried.")
    profile = InfluencerProfile.objects.filter(tenant_id=actor.tenant_id, influencer=influencer).first()
    creator_id = str(profile.external_influencer_id if profile else "").strip()
    archive_creator_id = creator_id
    if not search_handle and not creator_id:
        return {"status": "candidate", "reason": "external_id_missing", "message": "请人工确认达人 ID 后再查询；不会按昵称自动绑定。"}
    if not search_handle and (not creator_id.isascii() or not creator_id.isdecimal() or not 1 <= len(creator_id) <= 20 or int(creator_id) == 0):
        return {"status": "candidate", "reason": "external_id_untrusted", "message": "现有达人 ID 不是可信数字 ID，请人工核对。"}
    if not search_handle and InfluencerProfile.objects.filter(
        tenant_id=actor.tenant_id, external_influencer_id=creator_id,
    ).exclude(influencer_id=influencer_id).exists():
        return {"status": "candidate", "reason": "external_id_conflict", "message": "该达人 ID 关联了多个档案，请先人工核对。"}

    authorizations = list(MarketplaceStoreAuthorization.objects.select_related(
        "store", "integration_config"
    ).filter(tenant_id=actor.tenant_id, store_id=store_id, platform="tiktok", status="active")[:2])
    if len(authorizations) != 1:
        raise ValidationError("请选择本租户唯一有效的 TikTok Shop 店铺授权。")
    authorization = authorizations[0]
    require_collection_capability(authorization, "CREATOR")
    bindings = get_runtime_platform_config("tiktok").get("creator_query_bindings") or []
    if not binding_matches(authorization, bindings):
        raise PermissionDenied("该店铺未列入 TikTok 受控试点。")
    if not check_user_permission(actor, "integrations.run_live_readonly") or not integration_values_allowed(
        actor, "integrations.run_live_readonly", platform="tiktok",
        environment=authorization.integration_config.environment,
        regions=[authorization.region], config_id=authorization.integration_config_id,
        store_id=authorization.store_id,
    ):
        raise PermissionDenied("缺少该店铺真实只读查询权限。")
    if authorization.expires_at and authorization.expires_at <= timezone.now():
        raise ValidationError("TikTok Shop 授权已过期，请先完成 SaaS 续期。")

    open_id = None
    if verified_version is not None:
        open_id = verified_creator_open_id(tenant_id=actor.tenant_id, store_id=store_id,
                                           creator_id=creator_id, handle=influencer.handle)
        if open_id is None:
            return {"status": "candidate", "reason": "creator_open_id_unverified"}
    client = TikTokReadonlyClient(authorization.integration_config, authorization)
    observed_at = timezone.now()
    direct_source = None
    search_evidence = None
    historical = False
    if search_handle:
        handle = (influencer.handle or "").strip().lstrip("@")
        if (not influencer.handle and not archive_creator_id and lookup_job_id and commit_receipt is not None
                and re.fullmatch(r"@?[a-zA-Z0-9._-]{1,255}", (influencer.name or "").strip())):
            historical = True
            handle = normalize_tiktok_username(influencer.name)
        if not handle:
            return {"status": "candidate", "reason": "handle_missing"}
        # Refreshes and unknown numeric IDs need a fresh nickname search observation.
        refresh = lookup_job_id and (not archive_creator_id or TikTokCreatorProfileSnapshot.objects.filter(
            tenant_id=actor.tenant_id, influencer_id=influencer_id, identity_status="matched",
        ).exists())
        video_candidate, open_id, creator = None, None, None
        if not refresh:
            video_candidate, open_id, creator = _video_creator_lookup(
                client, tenant_id=actor.tenant_id, store_id=store_id, region=authorization.region, handle=handle,
            )
        source = "video"
        if video_candidate is None and lookup_job_id:
            source = "search"
            search_evidence = cached_search_evidence(tenant_id=actor.tenant_id, store_id=store_id,
                region=authorization.region, handle=handle, influencer_id=influencer_id, job_id=lookup_job_id)
            open_id = search_evidence[0]["creator_open_id"] if search_evidence else None
            video_candidate, open_id, creator = _open_id_creator_lookup(
                client, open_id=open_id, region=authorization.region, handle=handle, source=source,
            )
        if video_candidate is not None:
            if not creator_id and creator and lookup_job_id and commit_receipt is not None:
                uri = creator.get("profile_tt_uri")
                proof = re.match(r"^aweme://user/profile/([1-9][0-9]{0,19})(?:[?#]|$)", uri) if isinstance(uri, str) else None
                if proof and profile_uri_matches_creator(uri, proof.group(1)):
                    creator_id = proof.group(1)
            if (not creator or commit_receipt is None or
                    not profile_uri_matches_creator(creator.get("profile_tt_uri"), creator_id)):
                return video_candidate
            write_markets = allowed_countries(actor, "influencers.manage")
            if (not check_user_permission(actor, "influencers.manage")
                    or (write_markets is not None and authorization.region.upper() not in write_markets)):
                return video_candidate
            if InfluencerProfile.objects.filter(tenant_id=actor.tenant_id, external_influencer_id=creator_id).exclude(
                influencer_id=influencer_id,
            ).exists():
                return {"status": "candidate", "reason": "external_id_conflict"}
            direct_source = source
        else:
            rows = client.search_marketplace_creator_handle(handle)
            matches = [row for row in rows if str(row.get("username") or "").strip().lstrip("@").casefold() == handle.casefold()]
            if len(matches) != 1:
                return {"status": "candidate", "reason": "ambiguous" if matches else "not_on_first_page"}
            candidate = {key: str(matches[0].get(key) or "")[:255]
                         for key in ("username", "creator_open_id", "selection_region")}
            search_nickname = matches[0].get("nickname")
            if isinstance(search_nickname, str) and len(search_nickname) <= 160:
                candidate["nickname"] = search_nickname
            search_followers = matches[0].get("follower_count")
            if isinstance(search_followers, str) and re.fullmatch(r"[0-9]{1,19}", search_followers):
                search_followers = int(search_followers)
            if type(search_followers) is int and 0 <= search_followers <= 2**63 - 1:
                candidate["follower_count"] = search_followers
            candidate.update(observed_metrics(matches[0]))
            if lookup_job_id and commit_receipt is not None and archive_creator_id:
                result = refresh_known_creator(
                    actor=actor, influencer_id=influencer_id, store_id=store_id, region=authorization.region.upper(),
                    candidate=candidate, observed_at=observed_at, commit_receipt=commit_receipt)
                if result:
                    return result
            return {"status": "candidate", "reason": "handle_only_unverified", "candidate": candidate}
    elif verified_version is None:
        creator = client.fetch_marketplace_creator(creator_id)
    else:
        creator = client.fetch_verified_marketplace_creator(open_id, version=verified_version)
        if "creator_open_id" in creator and creator["creator_open_id"] != open_id:
            return {"status": "candidate", "reason": "creator_open_id_mismatch"}
    username = str(creator.get("username") or "").strip().lstrip("@")
    nickname = str(creator.get("nickname") or "").strip()
    region = str(creator.get("selection_region") or "").strip().upper()
    followers = creator.get("follower_count")
    if search_evidence:
        candidate = search_evidence[0]
        if not nickname and isinstance(candidate.get("nickname"), str):
            nickname = candidate["nickname"].strip()
        if followers is None:
            followers = candidate.get("follower_count")
    verified_lookup = direct_source is not None or verified_version is not None
    if verified_lookup and isinstance(followers, str) and re.fullmatch(r"[0-9]{1,19}", followers):
        followers = int(followers)
    if followers is not None and (type(followers) is not int or followers < 0 or followers > 2**63 - 1):
        raise ValidationError("TikTok Creator API returned an invalid follower count.")
    if len(username) > 255 or len(nickname) > 160 or len(region) > 8:
        raise ValidationError("TikTok Creator API returned an oversized identity field.")

    with transaction.atomic():
        _guard_creator_tenant(actor.tenant_id, bool(verified_version and commit_receipt is not None and archive_creator_id and
                                                  not search_handle and archive_creator_id == creator_id))
        current = Influencer.objects.select_for_update().get(pk=influencer_id, tenant_id=actor.tenant_id)
        current_profile = InfluencerProfile.objects.select_for_update().filter(
            influencer=current, tenant_id=actor.tenant_id,
        ).first()
        if current_profile is None:
            raise ValidationError("达人档案已在查询期间变化，请重新查询。")
        if current_profile.external_influencer_id.strip() != archive_creator_id:
            raise ValidationError("达人 ID 已在查询期间变化，请重新查询。")
        if InfluencerProfile.objects.filter(
            tenant_id=actor.tenant_id, external_influencer_id=creator_id,
        ).exclude(influencer_id=influencer_id).exists():
            raise ValidationError("达人 ID 已与其他档案冲突，请先人工核对。")
        if historical and (current.handle or current.name != influencer.name or current.status != "active"
                           or current.platform.lower() != "tiktok" or direct_source != "search"):
            return {"status": "candidate", "reason": "archive_identity_conflict"}
        if historical:
            # A unique API result cannot disambiguate two local drafts with the same name.
            drafts = Influencer.objects.filter(tenant_id=actor.tenant_id, platform__iexact="tiktok",
                                               handle="", is_deleted=False).exclude(pk=current.pk)
            if any(normalize_tiktok_username(name) == handle for name in drafts.values_list("name", flat=True)):
                return {"status": "candidate", "reason": "archive_identity_conflict"}
        expected_handle = handle if historical else current.handle
        if not region or not username:
            status = TikTokCreatorProfileSnapshot.IdentityStatus.INCOMPLETE
        elif region != authorization.region.upper():
            status = TikTokCreatorProfileSnapshot.IdentityStatus.REGION_MISMATCH
        elif normalize_tiktok_username(username) != normalize_tiktok_username(expected_handle):
            status = TikTokCreatorProfileSnapshot.IdentityStatus.HANDLE_MISMATCH
        else:
            status = TikTokCreatorProfileSnapshot.IdentityStatus.MATCHED
        if verified_lookup:
            if status != TikTokCreatorProfileSnapshot.IdentityStatus.MATCHED:
                return {"status": "candidate", "reason": status}
            if direct_source:
                if (current.is_deleted or not current_profile.is_active
                        or (current_profile.market or "").strip().lower() not in MARKETS.get(region, ())):
                    return {"status": "candidate", "reason": "video_archive_market_unconfirmed"}
                if direct_source == "video":
                    current_open_id = video_candidate_open_id(
                        tenant_id=actor.tenant_id, store_id=store_id, handle=current.handle,
                    )
                else:
                    current_open_id = cached_search_open_id(
                        tenant_id=actor.tenant_id, store_id=store_id, region=region, handle=expected_handle,
                        influencer_id=current.pk, job_id=lookup_job_id,
                    )
            else:
                current_open_id = verified_creator_open_id(
                    tenant_id=actor.tenant_id, store_id=store_id, creator_id=creator_id, handle=current.handle,
                )
            if current_open_id != open_id:
                return {"status": "candidate", "reason": "creator_open_id_evidence_changed"}
            if not nickname and followers is None:
                return {"status": "candidate", "reason": "verified_metrics_missing"}
            previous = TikTokCreatorProfileSnapshot.objects.filter(
                tenant_id=actor.tenant_id, influencer=current, store=authorization.store,
            ).first()
            if previous is not None and previous.fetched_at >= observed_at:
                return {"status": "candidate", "reason": "newer_snapshot_retained"}
            if (previous is not None and previous.identity_status == status
                    and previous.external_influencer_id == creator_id
                    and normalize_tiktok_username(previous.username) == normalize_tiktok_username(username)
                    and previous.selection_region == region):
                nickname = nickname or previous.nickname
                followers = previous.follower_count if followers is None else followers
            if not archive_creator_id:
                if (not direct_source or not lookup_job_id
                        or not is_valid_tiktok_username(expected_handle)
                        or influencer_has_active_restriction(current, for_update=True)
                        or influencer_identity_queryset(current, handle=expected_handle, for_update=True).exclude(pk=current.pk).exists()):
                    return {"status": "candidate", "reason": "archive_identity_conflict"}
                from .platform_accounts import InfluencerFormConflict, save_influencer_aggregate
                try:
                    # Both identity fields must roll back if the aggregate rejects the binding.
                    with transaction.atomic():
                        if historical:
                            current.handle = expected_handle
                            current.save(update_fields=["handle", "updated_at"])
                        save_influencer_aggregate(
                            user=actor, influencer_id=current.pk, expected_updated_at=current.updated_at,
                            payload={"profile": {"external_influencer_id": creator_id}},
                        )
                except (PermissionDenied, ValidationError, ModelValidationError, Http404, InfluencerFormConflict):
                    return {"status": "candidate", "reason": "numeric_id_binding_rejected"}
        snapshot, snapshot_created = TikTokCreatorProfileSnapshot.objects.update_or_create(
            tenant_id=actor.tenant_id, influencer=current, store=authorization.store,
            defaults={
                "fetched_by": actor, "external_influencer_id": creator_id,
                "username": username, "nickname": nickname, "follower_count": followers,
                "selection_region": region, "identity_status": status,
                "fetched_at": observed_at if verified_lookup else timezone.now(),
            },
        )
        metric_record = None
        if verified_lookup and status == TikTokCreatorProfileSnapshot.IdentityStatus.MATCHED:
            observations = [(creator, observed_at)]
            if search_evidence:
                observations.append(search_evidence)
            if not archive_creator_id:
                current_profile.refresh_from_db(fields=["historical_performance"])
            metric_record = update_snapshot_metrics(current_profile, snapshot, observations)
        write_operation_log(
            tenant=actor.tenant, user=actor, module="influencers", action="tiktok_creator_lookup",
            object_type="influencer", object_id=current.pk,
            after_data={"store_id": authorization.store_id, "identity_status": status},
        )
        preview = None if verified_lookup else verified_rename_preview(
            actor=actor, influencer=current, snapshot=snapshot, creator=creator,
        )
        if commit_receipt is not None:
            receipt = {"created": int(snapshot_created), "updated": int(not snapshot_created),
                       "skipped": 0, "identity_status": status, "snapshot_id": snapshot.pk}
            if metric_record and metric_record["metrics"]:
                receipt["creator_api_metrics"] = metric_record["metrics"]
                receipt["metric_observed_at"] = metric_record["metric_observed_at"]
            commit_receipt(receipt)
    return {"status": "saved", "snapshot": _snapshot_data(snapshot, current_profile.historical_performance), "rename_preview": preview}
