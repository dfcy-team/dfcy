import base64
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.contrib.auth.hashers import make_password
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIClient

from apps.influencers.models import Influencer, InfluencerProfile, TikTokCreatorProfileSnapshot, TikTokShopVideo
from apps.influencers.serializers import InfluencerPublicSerializer
from apps.influencers.tiktok_creator_lookup import available_tiktok_lookup_stores, lookup_tiktok_creator
from apps.influencers.tiktok_creator_lookup import _video_creator_lookup
from apps.influencers.creator_api_snapshot import NAMESPACE, observed_metrics, update_snapshot_metrics, snapshot_metrics
from apps.influencers.verified_market import filter_display_market, with_verified_market
from apps.integrations import automatic_refresh
from apps.integrations.models import (
    CollectionUnitReceipt, ConnectionCapability, InternalAPIClient, MarketplaceStoreAuthorization, SyncJob, SyncRun,
    TikTokTokenLeaseAudit,
    authorization_service_write,
)
from apps.integrations.production_settings import validate_runtime_config
from apps.integrations.readonly_clients import TikTokReadonlyClient
from apps.integrations.serializers import InternalAPIClientSerializer
from apps.masterdata.models import StoreMaster
from tests.test_lazada_store_authorization import lazada_context
from tests.test_marketplace_callback_acceptance import MANUAL, marketplace_callback


pytestmark = pytest.mark.django_db


def _tiktok_context(marketplace_callback):
    client, store, config, _, payload = marketplace_callback
    if config.platform != "tiktok":
        pytest.skip("TikTok-only pilot")
    assert client.post(MANUAL, payload, format="json").status_code == 200
    store.code = "TK1PH"
    store.save(update_fields=["code"])
    config.network_enabled = True
    config.sync_read_enabled = True
    config.save(update_fields=["network_enabled", "sync_read_enabled"])
    record = MarketplaceStoreAuthorization.objects.get(store=store)
    record.expires_at = timezone.now() + timedelta(hours=2)
    with authorization_service_write():
        record.save(update_fields=["expires_at", "updated_at"])
    ConnectionCapability.objects.update_or_create(
        authorization=record, capability_code="CREATOR",
        defaults={"read_enabled": True, "write_enabled": False, "status": "active"},
    )
    binding = {
        "tenant_id": record.tenant_id, "store_code": store.code,
        "region": record.region, "platform_store_id": record.platform_store_id,
    }
    return client, store, config, record, binding


def test_tiktok_pilot_binding_validation_is_exact():
    binding = {"tenant_id": 1, "store_code": "TK1PH", "region": "PH", "platform_store_id": "shop-1"}
    config = validate_runtime_config({"platforms": {"tiktok": {"auto_refresh_bindings": [binding]}}})
    assert config["platforms"]["tiktok"]["auto_refresh_bindings"] == [binding]
    with pytest.raises(Exception):
        validate_runtime_config({"platforms": {"tiktok": {"auto_refresh_bindings": [{**binding, "tenant_id": True}]}}})


@pytest.mark.parametrize("case", ["match", "conflict", "provider_mismatch", "stale", "other_store"])
def test_video_open_id_fast_path_stays_candidate_only(marketplace_callback, case):
    _, store, _, record, _ = _tiktok_context(marketplace_callback)
    open_id = "open_id_" + "a" * 24
    scope = {"tenant_id": record.tenant_id, "store_id": store.pk, "handle": "example_creator"}
    evidence = {
        "tenant_id": record.tenant_id, "store_id": store.pk, "creator_username": "example_creator",
        "creator_open_id": open_id, "source_api": "/analytics/202605/shop_videos/performance",
    }
    if case == "stale":
        evidence.update(last_seen_at=timezone.now() - timedelta(days=91),
                        first_seen_at=timezone.now() - timedelta(days=92))
    TikTokShopVideo.objects.create(external_video_id="video-1", **evidence)
    if case == "conflict":
        TikTokShopVideo.objects.create(
            external_video_id="video-2", **{**evidence, "creator_open_id": "open_id_" + "b" * 24},
        )
    if case == "other_store":
        scope["store_id"] += 10000
    client = Mock()
    client.fetch_verified_marketplace_creator.return_value = {
        "username": "someone_else" if case == "provider_mismatch" else "example_creator",
        "selection_region": record.region, "follower_count": "42",
    }
    result, _, _ = _video_creator_lookup(client, region=record.region, **scope)
    if case in ("conflict", "stale", "other_store"):
        assert result is None
        client.fetch_verified_marketplace_creator.assert_not_called()
    else:
        client.fetch_verified_marketplace_creator.assert_called_once_with(open_id, version="202608")
        assert result["status"] == "candidate"
        if case == "match":
            assert result["reason"] == "video_open_id_detail_unverified"
            assert result["candidate"]["follower_count"] == 42
        else:
            assert result["reason"] == "video_open_id_detail_identity_conflict"
    assert not TikTokCreatorProfileSnapshot.objects.filter(tenant_id=record.tenant_id).exists()


@pytest.mark.parametrize("case", ["matched", "wrong_id", "wrong_market", "no_receipt", "no_write_scope", "receipt_failed"])
def test_video_direct_lookup_writes_only_verified_snapshot(marketplace_callback, monkeypatch, case):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(
        tenant=record.tenant, code="uri-proof", name="Original", platform="TikTok",
        handle="creator.one", follower_count=9,
    )
    InfluencerProfile.objects.create(
        tenant=record.tenant, influencer=creator, external_influencer_id="123456789",
        market="TH" if case == "wrong_market" else record.region,
    )
    open_id = "creator_" + "a" * 30
    TikTokShopVideo.objects.create(
        tenant=record.tenant, store=store, creator_open_id=open_id, creator_username="creator.one",
        source_api="/analytics/202605/shop_videos/performance", external_video_id="one",
    )
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config",
                        lambda platform: {"creator_query_bindings": [binding]})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.allowed_countries",
                        lambda *args: set() if case == "no_write_scope" else {record.region})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("apps.integrations.readonly_clients.get_custody_backend", Mock())
    numeric = "987654321" if case == "wrong_id" else "123456789"
    fetch = Mock(return_value={"username": "creator.one", "selection_region": record.region,
                               "follower_count": "42", "profile_tt_uri": f"aweme://user/profile/{numeric}?sec_uid=opaque"})
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_verified_marketplace_creator", fetch)
    search = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "search_marketplace_creator_handle", search)
    receipt = None if case == "no_receipt" else Mock()
    kwargs = dict(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk,
                  search_handle=True, commit_receipt=receipt)
    if case == "receipt_failed":
        receipt.side_effect = RuntimeError("receipt failed")
        with pytest.raises(RuntimeError, match="receipt failed"):
            lookup_tiktok_creator(**kwargs)
    else:
        result = lookup_tiktok_creator(**kwargs)
        assert result["status"] == ("saved" if case == "matched" else "candidate")
    fetch.assert_called_once_with(open_id, version="202608")
    search.assert_not_called()
    snapshots = TikTokCreatorProfileSnapshot.objects.filter(influencer=creator)
    if case == "matched":
        snapshot = snapshots.get()
        assert (snapshot.external_influencer_id, snapshot.follower_count) == ("123456789", 42)
        receipt.assert_called_once_with({"created": 1, "updated": 0, "skipped": 0,
                                         "identity_status": "matched", "snapshot_id": snapshot.pk})
    else:
        assert not snapshots.exists()
    creator.refresh_from_db()
    assert (creator.handle, creator.name, creator.follower_count) == ("creator.one", "Original", 9)


@pytest.mark.parametrize("case", ["bound_receipt", "frozen_legacy", "wrong_store", "stale",
                                  "missing_numeric", "missing_no_uri", "missing_conflict", "missing_first_search",
                                  "missing_history", "missing_history_rejected", "missing_history_no_uri",
                                  "missing_history_duplicate", "missing_history_first"])
def test_search_candidate_reuses_only_bound_receipt(marketplace_callback, monkeypatch, case):
    _, store, config, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(tenant=record.tenant, code="search-proof", name="Original",
                                        handle="creator.one", platform="TikTok")
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator,
                                     external_influencer_id="" if case.startswith("missing_") else "123456789",
                                     market=record.region)
    if case == "missing_conflict":
        other = Influencer.objects.create(tenant=record.tenant, code="other-proof", name="Other",
                                          handle="other.creator", platform="TikTok")
        InfluencerProfile.objects.create(tenant=record.tenant, influencer=other, external_influencer_id="123456789")
    job = SyncJob.objects.create(tenant=record.tenant, integration_config=config, store_authorization=record,
                                 resource_type="creator_profile")
    run = SyncRun.objects.create(tenant=record.tenant, sync_job=job, run_id="search", idempotency_key="search",
                                masked_log={"runtime_budget": {"resolved_scope": {"collection_plan": {
                                    "rotation": {"store_id": store.pk},
                                }}}})
    open_id = "creator_" + "a" * 30
    result = {"reason": "handle_only_unverified", "candidate": {
        "creator_open_id": open_id, "username": creator.handle, "selection_region": record.region,
    }}
    if case.startswith("missing_history"):
        creator.name = "@Creator.One"
        creator.handle = ""
        creator.save()
        if case == "missing_history_duplicate":
            Influencer.objects.create(tenant=record.tenant, code="duplicate-draft", name="creator.one",
                                      handle="", platform="TikTok")
    if case in ("missing_numeric", "missing_first_search"):
        result["candidate"].update({
            "avatar_url": "https://p16.tiktokcdn.com/avatar.jpg", "category_ids": ["123", "456"],
            "avg_ec_video_view_count": 300, "avg_ec_live_uv": 0,
            "gmv": {"amount": "125.34", "currency": "PHP"},
        })
    if case != "frozen_legacy":
        result["candidate_store_id"] = store.pk + (1 if case == "wrong_store" else 0)
    first = case in ("missing_first_search", "missing_history_first")
    old = None if first else CollectionUnitReceipt.objects.create(
        sync_run=run, unit_key=f"creator_profile:{creator.pk}", result=result,
    )
    if case == "stale":
        CollectionUnitReceipt.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=8))
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config",
                        lambda platform: {"creator_query_bindings": [binding]})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.allowed_countries", lambda *args: {record.region})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("apps.integrations.readonly_clients.get_custody_backend", Mock())
    detail = Mock(return_value={"username": creator.handle, "selection_region": record.region,
                               "follower_count": 42, "profile_tt_uri": "" if case.endswith("no_uri")
                               else "aweme://user/profile/123456789"})
    if case.startswith("missing_history"):
        detail.return_value["username"] = "creator.one"
        if case == "missing_history_rejected":
            from rest_framework.exceptions import ValidationError
            monkeypatch.setattr("apps.influencers.platform_accounts.save_influencer_aggregate",
                                Mock(side_effect=ValidationError("rejected")))
    search = Mock(return_value=[result["candidate"]] if first else [])
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_verified_marketplace_creator", detail)
    monkeypatch.setattr(TikTokReadonlyClient, "search_marketplace_creator_handle", search)
    result = lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk,
                                   search_handle=True, commit_receipt=Mock(), lookup_job_id=job.pk)
    if case == "missing_history_first":
        creator.refresh_from_db()
        assert not creator.handle and not creator.profile.external_influencer_id
        assert result["reason"] == "handle_only_unverified"
        search.assert_called_once_with("creator.one")
        detail.assert_not_called()
    elif case.startswith("missing_history"):
        creator.refresh_from_db()
        accepted = case == "missing_history"
        assert creator.handle == ("creator.one" if accepted else "")
        assert creator.profile.external_influencer_id == ("123456789" if accepted else "")
        assert TikTokCreatorProfileSnapshot.objects.filter(influencer=creator).exists() == accepted
        search.assert_not_called()
    elif case in ("bound_receipt", "frozen_legacy", "missing_numeric"):
        assert result["snapshot"]["follower_count"] == 42
        detail.assert_called_once_with(open_id, version="202608")
        search.assert_not_called()
        if case == "missing_numeric":
            profile = InfluencerProfile.objects.get(influencer=creator)
            assert profile.external_influencer_id == "123456789"
            assert result["snapshot"]["avg_ec_video_view_count"] == 300
            assert result["snapshot"]["avg_ec_live_uv"] == 0
            assert result["snapshot"]["gmv"] == {"amount": "125.34", "currency": "PHP"}
            assert result["snapshot"]["category_ids"] == ["123", "456"]
            assert result["snapshot"]["avatar_url"].startswith("https://")
            assert NAMESPACE in profile.historical_performance
    elif case == "missing_first_search":
        assert result["reason"] == "handle_only_unverified"
        assert result["candidate"]["creator_open_id"] == open_id
        assert result["candidate"]["gmv"] == {"amount": "125.34", "currency": "PHP"}
        assert result["candidate"]["avg_ec_live_uv"] == 0
        assert InfluencerProfile.objects.get(influencer=creator).external_influencer_id == ""
        search.assert_called_once_with(creator.handle)
        detail.assert_not_called()
    elif case in ("missing_no_uri", "missing_conflict"):
        assert result["status"] == "candidate"
        assert InfluencerProfile.objects.get(influencer=creator).external_influencer_id == ""
        assert not TikTokCreatorProfileSnapshot.objects.filter(influencer=creator).exists()
        detail.assert_called_once_with(open_id, version="202608")
        search.assert_not_called()
    else:
        assert result["reason"] == "not_on_first_page"
        detail.assert_not_called()
        search.assert_called_once_with(creator.handle)
        assert not TikTokCreatorProfileSnapshot.objects.filter(influencer=creator).exists()


def test_creator_api_metrics_preserve_verified_values_and_business_history(marketplace_callback):
    _, store, _, record, _ = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(tenant=record.tenant, code="metrics-creator", name="Original",
                                        handle="creator.metrics", platform="TikTok")
    profile = InfluencerProfile.objects.create(
        tenant=record.tenant, influencer=creator, market=record.region, external_influencer_id="987654321",
        historical_performance={"business": {"gmv": "9.50"}},
    )
    now = timezone.now()
    snapshot = TikTokCreatorProfileSnapshot.objects.create(
        tenant=record.tenant, influencer=creator, store=store, fetched_by=record.updated_by,
        external_influencer_id="987654321", username=creator.handle, selection_region=record.region,
        identity_status="matched", fetched_at=now,
    )
    older = now - timedelta(days=1)
    update_snapshot_metrics(profile, snapshot, [({
        "avatar": {"url": "https://p16.tiktokcdn.com/profile.png"},
        "category_ids": ["123"], "avg_ec_video_view_count": "25", "avg_ec_live_uv": 0,
        "gmv": {"amount": "42.10", "currency": "USD"},
    }, older), ({"avg_ec_video_view_count": 30}, now)])
    data = snapshot_metrics(snapshot, profile.historical_performance)
    assert data["avg_ec_video_view_count"] == 30
    assert data["avg_ec_live_uv"] == 0
    assert data["gmv"] == {"amount": "42.10", "currency": "USD"}
    assert data["metric_observed_at"]["gmv"] == older.isoformat()
    snapshot.fetched_at = now + timedelta(days=1)
    snapshot.save(update_fields=["fetched_at"])
    update_snapshot_metrics(profile, snapshot, [({
        "avatar": {"url": "http://untrusted.example/avatar"}, "avg_ec_live_uv": 12,
        "gmv": {"amount": "-2", "currency": "USD"},
    }, snapshot.fetched_at)])
    data = snapshot_metrics(snapshot, profile.historical_performance)
    assert data["avg_ec_live_uv"] == 12 and data["avg_ec_video_view_count"] == 30
    assert data["gmv"]["amount"] == "42.10" and data["avatar_url"].startswith("https://")
    assert profile.historical_performance["business"] == {"gmv": "9.50"}
    assert observed_metrics({"avg_ec_live_uv": False, "category_ids": ["bad"]}) == {}


def test_existing_creator_refreshes_by_nickname_then_updates_same_snapshot(marketplace_callback, monkeypatch):
    _, store, config, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(tenant=record.tenant, code="repeat", name="Original",
                                        handle="creator.repeat", platform="TikTok")
    profile = InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator,
                                               market=record.region, external_influencer_id="123456789")
    old_snapshot = TikTokCreatorProfileSnapshot.objects.create(
        tenant=record.tenant, influencer=creator, store=store, fetched_by=record.updated_by,
        external_influencer_id="123456789", username=creator.handle, selection_region=record.region,
        identity_status="matched", fetched_at=timezone.now() - timedelta(days=8), follower_count=10,
    )
    job = SyncJob.objects.create(tenant=record.tenant, integration_config=config, store_authorization=record,
                                 resource_type="creator_profile")
    open_id = "creator_" + "a" * 30
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config",
                        lambda platform: {"creator_query_bindings": [binding]})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.allowed_countries", lambda *args: {record.region})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("apps.integrations.readonly_clients.get_custody_backend", Mock())
    search = Mock(return_value=[{"username": creator.handle, "creator_open_id": open_id,
                                "selection_region": record.region, "nickname": "New name", "follower_count": 42,
                                "avg_ec_video_view_count": 125, "gmv": {"amount": "7.50", "currency": "USD"}}])
    detail = Mock(return_value={"username": creator.handle, "selection_region": record.region,
                               "profile_tt_uri": "aweme://user/profile/123456789"})
    monkeypatch.setattr(TikTokReadonlyClient, "search_marketplace_creator_handle", search)
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_verified_marketplace_creator", detail)
    callback = Mock()
    args = dict(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk, search_handle=True,
                commit_receipt=callback, lookup_job_id=job.pk)
    result = lookup_tiktok_creator(**args)
    assert result["status"] == "saved"
    assert callback.call_count == 1
    assert callback.call_args.args[0]["identity_source"] == "verified_archive_handle"
    assert result["snapshot"]["follower_count"] == 42
    assert result["snapshot"]["nickname"] == "New name"
    assert result["snapshot"]["avg_ec_video_view_count"] == 125
    assert callback.call_args.args[0]["updated"] == 1
    assert callback.call_args.args[0]["snapshot_id"] == old_snapshot.pk
    assert callback.call_args.args[0]["creator_api_metrics"]["gmv"]["amount"] == "7.50"
    assert TikTokCreatorProfileSnapshot.objects.filter(influencer=creator).count() == 1
    profile.refresh_from_db()
    assert profile.external_influencer_id == "123456789"
    search.assert_called_once_with(creator.handle)
    detail.assert_not_called()


def test_even_exact_tiktok_binding_cannot_refresh_when_global_switch_is_off(monkeypatch):
    binding = {"tenant_id": 1, "store_code": "TK1PH", "region": "PH", "platform_store_id": "shop-1"}
    monkeypatch.setattr(automatic_refresh, "get_runtime_platform_config", lambda platform: {
        "auto_refresh_enabled": False, "auto_refresh_bindings": [binding],
    })
    record = MarketplaceStoreAuthorization(platform="tiktok", tenant_id=1, store=StoreMaster(code="TK1PH"),
                                           region="PH", platform_store_id="shop-1")
    assert not automatic_refresh._refresh_enabled_for_record(record)
    record.platform_store_id = "other-shop"
    assert not automatic_refresh._refresh_enabled_for_record(record)
    record.platform_store_id = "shop-1"
    record.tenant_id = 2
    assert not automatic_refresh._refresh_enabled_for_record(record)


def test_creator_client_needs_saved_scope_before_network(monkeypatch):
    client = object.__new__(TikTokReadonlyClient)
    client.authorization = SimpleNamespace(scopes=[], shop_cipher="cipher")
    client._request = Mock()
    monkeypatch.setattr("apps.integrations.readonly_clients.get_runtime_platform_config", lambda platform: {
        "affiliate_seller_creator_scope": "seller.affiliate_collaboration.read",
    })
    with pytest.raises(ValidationError, match="scope"):
        client.fetch_marketplace_creator("123456789")
    client._request.assert_not_called()
    client.authorization.scopes = ["seller.affiliate_collaboration.read"]
    client._request.return_value = {"data": {"creator": {"username": "creator.one", "follower_count": 42}}}
    result = client.fetch_marketplace_creator("123456789")
    assert result["follower_count"] == 42
    assert client._request.call_args.args[0] == "/affiliate_seller/202406/marketplace_creators/123456789"


def test_batch_creator_client_stops_on_shared_cooldown_and_does_not_retry_invalid_request(monkeypatch):
    from apps.integrations.oauth_errors import OAUTH_PROVIDER_ERROR, OAUTH_RATE_LIMITED, OAuthFlowError
    from apps.integrations.readonly_clients import ReadonlyConfigurationError

    client = object.__new__(TikTokReadonlyClient)
    scope = "seller.creator_marketplace.read"
    client.authorization = SimpleNamespace(scopes=[scope], shop_cipher="cipher")
    monkeypatch.setattr("apps.integrations.readonly_clients.get_runtime_platform_config", lambda platform: {
        "affiliate_seller_creator_read_approved": True, "affiliate_seller_creator_scope": scope,
    })
    broker = Mock()
    broker.eval.side_effect = [(1, 8000), (0, 0)]
    monkeypatch.setattr("redis.Redis.from_url", lambda *args, **kwargs: broker)
    rejected = OAuthFlowError(OAUTH_PROVIDER_ERROR)
    rejected.platform_error_code = "36009004"
    client._request = Mock(side_effect=rejected)
    open_id = "creator_" + "b" * 30
    with pytest.raises(OAuthFlowError) as info:
        client.fetch_verified_marketplace_creator(open_id, version="202608")
    assert info.value.controlled_code == OAUTH_RATE_LIMITED
    client._request.assert_not_called()
    with pytest.raises(ReadonlyConfigurationError, match="36009004"):
        client.fetch_verified_marketplace_creator(open_id, version="202608")
    client._request.assert_called_once()
    assert client._request.call_args.kwargs["creator_diagnostics"] is True


def test_missing_creator_id_is_candidate_without_network(marketplace_callback, monkeypatch):
    _, _, _, record, _ = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(tenant=record.tenant, code="missing-id", name="Missing", platform="TikTok")
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="")
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)
    result = lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=record.store_id)
    assert result["reason"] == "external_id_missing"
    assert not TikTokCreatorProfileSnapshot.objects.exists()
    fetch.assert_not_called()


def test_conflicting_creator_id_is_candidate_without_network(marketplace_callback, monkeypatch):
    _, _, _, record, _ = _tiktok_context(marketplace_callback)
    creators = [
        Influencer.objects.create(tenant=record.tenant, code=f"duplicate-{index}", name=f"Creator {index}", platform="TikTok")
        for index in range(2)
    ]
    for creator in creators:
        InfluencerProfile.objects.create(
            tenant=record.tenant, influencer=creator, external_influencer_id="123456789",
        )
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)

    result = lookup_tiktok_creator(actor=record.updated_by, influencer_id=creators[0].pk, store_id=record.store_id)
    assert result["reason"] == "external_id_conflict"
    assert not TikTokCreatorProfileSnapshot.objects.exists()
    fetch.assert_not_called()


def test_token_client_binding_cannot_cross_tenant_or_share_resources(marketplace_callback):
    _, store, _, record, _ = _tiktok_context(marketplace_callback)
    serializer = InternalAPIClientSerializer(context={"request": SimpleNamespace(user=record.updated_by)})
    valid = {
        "caller_type": InternalAPIClient.CallerType.INTERNAL_SYSTEM,
        "resources": {}, "tiktok_token_store": store, "allow_sso_login": False,
    }
    assert serializer.validate(valid) == valid
    with pytest.raises(ValidationError, match="Token clients cannot also read resources"):
        serializer.validate({**valid, "resources": {"orders": ["id"]}})
    with pytest.raises(ValidationError, match="own-tenant"):
        serializer.validate({**valid, "tiktok_token_store": SimpleNamespace(
            tenant_id=record.tenant_id + 1, code="TK1PH", platform=store.platform,
        )})


@pytest.mark.parametrize("include_config_id", [False, True])
def test_creator_lookup_saves_projection_but_does_not_rewrite_identity(marketplace_callback, monkeypatch, include_config_id):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    if include_config_id:
        binding["integration_config_id"] = record.integration_config_id
    actor = record.updated_by
    creator = Influencer.objects.create(
        tenant=record.tenant, code="trusted-id", name="Old name", platform="TikTok", handle="creator.one",
        follower_count=7,
    )
    legacy_market = "MY" if record.region != "MY" else "PH"
    profile = InfluencerProfile.objects.create(
        tenant=record.tenant, influencer=creator, external_influencer_id="123456789",
        display_name="Old name", market=legacy_market,
    )
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    fetch = Mock(return_value={"username": "creator.one", "nickname": "Fresh", "selection_region": record.region, "follower_count": 123})
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)
    monkeypatch.setattr("apps.integrations.readonly_clients.get_custody_backend", Mock())
    result = lookup_tiktok_creator(actor=actor, influencer_id=creator.pk, store_id=store.pk)
    assert result["snapshot"]["identity_status"] == "matched"
    assert result["snapshot"]["follower_count"] == 123
    fetch.assert_called_once_with("123456789")
    creator.refresh_from_db()
    profile.refresh_from_db()
    assert (creator.handle, creator.follower_count, profile.display_name) == ("creator.one", 7, "Old name")
    assert profile.market == legacy_market
    rows = with_verified_market(Influencer.objects.filter(pk=creator.pk).select_related("profile"))
    market = InfluencerPublicSerializer(rows.get()).data["profile"]
    assert market["market_source"] == "tiktok_verified"
    from apps.influencers import verified_market
    monkeypatch.setattr(verified_market, "has_all_scope", lambda *args: True)
    snapshot = TikTokCreatorProfileSnapshot.objects.get(influencer=creator, store=store)
    snapshot.follower_count = 507
    snapshot.save(update_fields=["follower_count"])
    update_snapshot_metrics(profile, snapshot, [({"avg_ec_video_view_count": 96, "avg_ec_live_uv": 17}, snapshot.fetched_at)])
    display = with_verified_market(Influencer.objects.filter(pk=creator.pk).select_related("profile"), viewer=actor)
    for row in (display.get(), list(display)[0]):
        payload = InfluencerPublicSerializer(row).data
        assert payload["follower_count"] == 507
        assert payload["profile"]["average_video_views"] == 96
        assert payload["profile"]["average_live_views"] == 17
        assert "account_nickname" not in payload
        from apps.influencers.serializers import InfluencerNicknameSerializer
        assert InfluencerNicknameSerializer(row).data["account_nickname"] == "Old name"
        row.profile.display_name = row.handle
        assert InfluencerNicknameSerializer(row).data["account_nickname"] == "Fresh"
    assert InfluencerPublicSerializer(rows.get()).data["follower_count"] == 7
    snapshot.follower_count = 0
    snapshot.save(update_fields=["follower_count"])
    update_snapshot_metrics(profile, snapshot, [({"avg_ec_video_view_count": 0, "avg_ec_live_uv": 0}, snapshot.fetched_at)])
    payload = InfluencerPublicSerializer(display.get()).data
    assert payload["follower_count"] == payload["profile"]["average_video_views"] == 0
    assert payload["profile"]["average_live_views"] == 0
    creator.refresh_from_db()
    assert creator.follower_count == 7
    assert filter_display_market(rows, record.region, record.tenant_id).exists()
    assert filter_display_market(rows, market["market"], record.tenant_id).exists()
    assert not filter_display_market(rows, legacy_market, record.tenant_id).exists()
    profile.external_influencer_id = "999"
    profile.save(update_fields=["external_influencer_id"])
    assert rows.get()._verified_market is None
    profile.external_influencer_id = "123456789"
    profile.save(update_fields=["external_influencer_id"])
    fetch.return_value = {"username": "different", "nickname": "Fresh", "selection_region": record.region, "follower_count": 321}
    result = lookup_tiktok_creator(actor=actor, influencer_id=creator.pk, store_id=store.pk)
    assert result["snapshot"]["identity_status"] == "handle_mismatch"
    assert TikTokCreatorProfileSnapshot.objects.count() == 1
    assert rows.get()._verified_market is None
    assert filter_display_market(rows, legacy_market, record.tenant_id).exists()


def test_batch_creator_write_requires_paired_shop_evidence(marketplace_callback, monkeypatch):
    from apps.influencers.models import TikTokShopVideo

    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(
        tenant=record.tenant, code="batch-evidence", name="Original", platform="TikTok",
        handle="creator.one", follower_count=9,
    )
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="123456789")
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config",
                        lambda platform: {"creator_query_bindings": [binding]})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("apps.integrations.readonly_clients.get_custody_backend", Mock())
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_verified_marketplace_creator", fetch)
    args = dict(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk, verified_version="202608")
    open_id = "creator_" + "a" * 30
    evidence = dict(tenant=record.tenant, store=store, creator_open_id=open_id,
                    creator_username="creator.one", creator_username_normalized="creator.one",
                    source_api="/analytics/202605/shop_videos/performance")
    video = TikTokShopVideo.objects.create(**evidence, external_video_id="one")
    assert lookup_tiktok_creator(**args)["reason"] == "creator_open_id_unverified"
    fetch.assert_not_called()
    video.creator_id = "123456789"
    video.save(update_fields=["creator_id"])
    fetch.return_value = {"username": "wrong-handle", "selection_region": record.region, "follower_count": 300}
    assert lookup_tiktok_creator(**args)["reason"] == "handle_mismatch"
    assert not TikTokCreatorProfileSnapshot.objects.filter(influencer=creator).exists()
    fetch.return_value = {"username": "creator.one", "selection_region": record.region,
                          "follower_count": "123", "nickname": "Verified"}
    assert lookup_tiktok_creator(**args)["snapshot"]["follower_count"] == 123
    fetch.assert_called_with(open_id, version="202608")
    fetch.return_value.pop("nickname")
    assert lookup_tiktok_creator(**args)["snapshot"]["nickname"] == "Verified"
    creator.refresh_from_db()
    assert (creator.name, creator.follower_count) == ("Original", 9)
    TikTokShopVideo.objects.create(**evidence, external_video_id="two", creator_id="999999999")
    assert lookup_tiktok_creator(**args)["reason"] == "creator_open_id_unverified"


def test_creator_lookup_disabled_matrix_blocks_before_network(marketplace_callback, monkeypatch):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    ConnectionCapability.objects.filter(authorization=record, capability_code="CREATOR").update(read_enabled=False)
    creator = Influencer.objects.create(
        tenant=record.tenant, code="disabled-matrix", name="Creator", platform="TikTok", handle="creator.one",
    )
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="123456789")
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)
    with pytest.raises(PermissionDenied, match="CREATOR read capability is disabled"):
        lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk)
    fetch.assert_not_called()
    assert not TikTokCreatorProfileSnapshot.objects.exists()


def test_creator_lookup_rejects_mismatched_config_binding_before_network(marketplace_callback, monkeypatch):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(
        tenant=record.tenant, code="wrong-config", name="Creator", platform="TikTok", handle="creator.one",
    )
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="123456789")
    binding["integration_config_id"] = record.integration_config_id + 1
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)

    with pytest.raises(PermissionDenied, match="受控试点"):
        lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk)
    fetch.assert_not_called()


def test_available_creator_lookup_stores_accept_config_binding(marketplace_callback, monkeypatch):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    binding["integration_config_id"] = record.integration_config_id
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)

    assert available_tiktok_lookup_stores(record.updated_by) == [
        {"id": store.pk, "code": store.code, "region": record.region},
    ]


def test_creator_lookup_requires_store_read_permission_even_when_pilot_bound(marketplace_callback, monkeypatch):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(
        tenant=record.tenant, code="permission-denied", name="Creator", platform="TikTok", handle="creator.one",
    )
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="123456789")
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: False)
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)

    with pytest.raises(PermissionDenied, match="真实只读查询权限"):
        lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk)
    fetch.assert_not_called()


@pytest.mark.parametrize("mismatch", ["tenant_id", "store_code", "region", "integration_config_id"])
def test_creator_lookup_rejects_wrong_binding_identity(marketplace_callback, monkeypatch, mismatch):
    _, store, _, record, binding = _tiktok_context(marketplace_callback)
    creator = Influencer.objects.create(
        tenant=record.tenant, code=f"wrong-{mismatch}", name="Creator", platform="TikTok", handle="creator.one",
    )
    InfluencerProfile.objects.create(tenant=record.tenant, influencer=creator, external_influencer_id="123456789")
    binding["integration_config_id"] = record.integration_config_id
    binding[mismatch] = {
        "tenant_id": record.tenant_id + 1,
        "store_code": "OTHER",
        "region": "US",
        "integration_config_id": record.integration_config_id + 1,
    }[mismatch]
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.get_runtime_platform_config", lambda platform: {
        "creator_query_bindings": [binding],
    })
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.check_user_permission", lambda *args: True)
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.integration_values_allowed", lambda *args, **kwargs: True)
    fetch = Mock()
    monkeypatch.setattr(TikTokReadonlyClient, "fetch_marketplace_creator", fetch)

    with pytest.raises(PermissionDenied, match="受控试点"):
        lookup_tiktok_creator(actor=record.updated_by, influencer_id=creator.pk, store_id=store.pk)
    fetch.assert_not_called()


@pytest.mark.parametrize("config_app_key,runtime_app_key,expected_app_key", [
    ("", "synthetic-app-key", "synthetic-app-key"),
    ("config-app-b", "runtime-app-a", "config-app-b"),
    ("config-app-b", "", "config-app-b"),
    ("", "", None),
])
def test_token_handoff_is_single_store_https_and_audited(
    marketplace_callback, monkeypatch, config_app_key, runtime_app_key, expected_app_key,
):
    _, store, config, record, binding = _tiktok_context(marketplace_callback)
    config.platform_config = {**(config.platform_config or {}), "app_key": config_app_key}
    config.save(update_fields=["platform_config"])
    actor = record.updated_by
    client_id, secret = "pilot-client", "synthetic-secret"
    InternalAPIClient.objects.create(
        tenant=record.tenant, name="Pilot token reader", caller_type="internal_system",
        client_id=client_id, secret_hash=make_password(secret), secret_prefix="synthetic",
        secret_fingerprint="a" * 64, resources={}, tiktok_token_store=store,
        allowed_cidrs=["127.0.0.1/32"], rate_limit_per_minute=5,
        status="active", approval_status="approved", created_by=actor, updated_by=actor,
    )
    monkeypatch.setattr("apps.integrations.internal_token_broker.get_runtime_platform_config", lambda platform: {
        "access_handoff_approved": True, "contract_approved": True, "auto_refresh_bindings": [binding],
        "app_id": runtime_app_key,
    })
    monkeypatch.setattr("apps.integrations.internal_token_broker.get_runtime_setting", lambda *args, **kwargs: True)
    monkeypatch.setattr("apps.integrations.internal_token_broker.is_module_enabled", lambda name: True)
    custody = Mock()
    custody.retrieve_access_token.return_value = "synthetic-access-token"
    monkeypatch.setattr("apps.integrations.internal_token_broker.get_custody_backend", lambda: custody)
    api = APIClient()
    headers = {"HTTP_AUTHORIZATION": "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()}
    url = "/api/internal-readonly/v1/tiktok-shop-token/"
    assert api.get(url, **headers).status_code == 403
    custody.retrieve_access_token.assert_not_called()
    response = api.get(url, secure=True, **headers)
    if expected_app_key is None:
        assert response.status_code == 503
        custody.retrieve_access_token.assert_not_called()
        assert TikTokTokenLeaseAudit.objects.count() == 0
        return
    assert response.status_code == 200, response.data
    assert response.data["data"]["store_code"] == store.code
    assert response.data["data"]["app_key"] == expected_app_key
    assert response.data["data"]["shop_cipher"] == record.shop_cipher
    assert response.data["data"]["access_token"] == "synthetic-access-token"
    assert "refresh_token" not in str(response.data)
    assert response["Cache-Control"].startswith("no-store")
    assert TikTokTokenLeaseAudit.objects.count() == 1
    assert "synthetic-access-token" not in str(TikTokTokenLeaseAudit.objects.values().first())
