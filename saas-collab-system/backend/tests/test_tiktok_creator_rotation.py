from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.accounts.models import CustomUser
from apps.influencers.models import Influencer, InfluencerProfile, TikTokCreatorProfileSnapshot, TikTokShopVideo
from apps.masterdata.models import PlatformMaster, StoreMaster
from apps.tenants.models import Tenant

from apps.influencers.tiktok_creator_rotation import CreatorSearchEvidence, plan_market_rotation
from apps.integrations import collection_sync
from apps.integrations.models import CollectionUnitReceipt, PlatformIntegrationConfig, SyncCursor, SyncJob, SyncRun


@pytest.mark.django_db
def test_known_refresh_needs_consistent_snapshot(monkeypatch):
    from apps.influencers import tiktok_creator_lookup as lookup
    monkeypatch.setattr(lookup, "allowed_countries", lambda *args: {"PH"})
    monkeypatch.setattr(lookup, "check_user_permission", lambda *args: True)
    tenant = Tenant.objects.create(code="known", name="Known")
    actor = CustomUser.objects.create_user(username="known", tenant=tenant, user_type="internal")
    platform = PlatformMaster.objects.create(tenant=tenant, code="tk", name="TikTok")
    store = StoreMaster.objects.create(tenant=tenant, platform=platform, code="shop", name="Shop", country_code="PH")
    person = Influencer.objects.create(tenant=tenant, code="known", name="Known", handle="known", platform="tiktok")
    profile = InfluencerProfile.objects.create(tenant=tenant, influencer=person, external_influencer_id="123", market="PH")
    receipts = []
    args = dict(actor=actor, influencer_id=person.pk, store_id=store.pk, region="PH", observed_at=timezone.now(),
                candidate=dict(username="known", selection_region="PH", creator_open_id="a"*30,
                               follower_count=507, avg_ec_video_view_count=96),
                commit_receipt=receipts.append)
    assert lookup.refresh_known_creator(**args) is None
    snap = TikTokCreatorProfileSnapshot.objects.create(
        tenant=tenant, influencer=person, store=store, fetched_by=actor, identity_status="matched",
        external_influencer_id="456", username="known", selection_region="PH", fetched_at=timezone.now()-timedelta(days=1))
    assert lookup.refresh_known_creator(**args)["reason"] == "archive_identity_conflict"
    snap.external_influencer_id = "123"
    snap.save()
    assert lookup.refresh_known_creator(**args)["status"] == "saved"
    assert lookup.refresh_known_creator(**args)["reason"] == "snapshot_already_current"
    snap.refresh_from_db()
    profile.refresh_from_db()
    assert snap.follower_count == 507 and profile.external_influencer_id == "123"
    assert len(receipts) == 1 and receipts[0]["creator_api_metrics"]["avg_ec_video_view_count"] == 96


def page(token, *rows, key="seed"):
    return {"next_page_token": token, "search_key": key, "creators": list(rows)}


def creator(username, identifier="target"):
    return {"username": username, "creator_open_id": identifier, "selection_region": "PH"}


def test_no_match_is_not_final_until_pagination_exhausted():
    run = CreatorSearchEvidence("@target")
    run.accept(page("page2", creator("other")))
    assert (run.status, run.token, run.search_key) == ("incomplete", "page2", "seed")
    run.accept(page("", creator("TARGET")))
    assert run.status == "candidate"


def test_candidate_is_not_accepted_if_later_page_contains_another_identity():
    run = CreatorSearchEvidence("target")
    run.accept(page("page2", creator("target")))
    assert run.status == "incomplete"
    run.accept(page("", creator("target", "other-id")))
    assert run.status == "conflict"


def test_repeated_cursor_and_missing_token_do_not_advance():
    run = CreatorSearchEvidence("target")
    run.accept(page("page2", creator("other")))
    for broken in (page("page2", creator("target")), {"creators": []}, page("", key="changed")):
        with pytest.raises(ValueError):
            run.accept(broken)
        assert run.token == "page2"
        assert run.status == "incomplete"
    run.accept(page(""))
    assert run.status == "not_found"


@pytest.mark.parametrize("args", [{"market": "bad"}, {"limit": 21}, {"after": -1}, {"tenant_id": True}])
def test_rotation_rejects_unsafe_plan_parameters_before_accessing_database(args):
    scope = {"tenant_id": 1, "market": "PH", **args}
    with pytest.raises(ValueError):
        plan_market_rotation(**scope)


def test_only_verified_batch_can_plan_twenty_and_uses_a_separate_cursor():
    policy = {"actor_id": 1, "market_rotation": {"batch_size": 20, "shard_count": 1, "shard_index": 0}}
    with pytest.raises(ValidationError):
        collection_sync.collection_plan(policy, "creator_profile", timezone.now().date())
    policy["market_rotation"]["verified_version"] = "202608"
    plan = collection_sync.collection_plan(policy, "creator_profile", timezone.now().date())
    assert plan["rotation"]["batch_size"] == 20
    assert plan["units"] == []
    profile = {**plan["rotation"], "store_id": 7, "market": "PH"}
    job = SimpleNamespace(tenant_id=1, pk=7)
    assert collection_sync._rotation_cursor(job, profile)[1].startswith("creator-verified-v1:")


@pytest.mark.django_db
def test_rotation_is_tenant_scoped_and_skips_matches_and_conflicting_ids():
    tenant = Tenant.objects.create(code="rotation", name="Rotation")
    other = Tenant.objects.create(code="rotation-two", name="Other")
    actor = CustomUser.objects.create_user(username="rotation-actor", tenant=tenant, user_type="internal")
    platform = PlatformMaster.objects.create(tenant=tenant, code="tk", name="TikTok")
    store = StoreMaster.objects.create(tenant=tenant, platform=platform, code="shop", name="Shop", country_code="PH")

    def add(ref, market="PH", owner=tenant):
        n = Influencer.objects.filter(tenant=owner).count()
        row = Influencer.objects.create(tenant=owner, code=f"creator-{n}", name=f"Creator {n}",
                                        handle=f"rotation_creator_{n}", platform="tiktok")
        InfluencerProfile.objects.create(tenant=owner, influencer=row, external_influencer_id=ref, market=market)
        return row

    a = add("101", "\u83f2\u5f8b\u5bbe")
    b = add("102", " ph ")
    done = add("103")
    add("104", "TH")
    add("105")
    add("105")
    add("101", owner=other)
    TikTokCreatorProfileSnapshot.objects.create(
        tenant=tenant, influencer=done, store=store, fetched_by=actor, external_influencer_id="103",
        identity_status="matched", fetched_at=timezone.now(),
    )
    assert plan_market_rotation(tenant_id=tenant.pk, market="PH", limit=1) == [a.pk]
    assert plan_market_rotation(tenant_id=tenant.pk, market="PH", after=a.pk) == [b.pk]
    shards = [set(plan_market_rotation(tenant_id=tenant.pk, market="PH", shard_count=2, shard_index=i))
              for i in (0, 1)]
    assert shards[0].isdisjoint(shards[1])
    assert set.union(*shards) == {a.pk, b.pk}
    missing = add("")
    add("", "TH")
    job = SimpleNamespace(tenant_id=tenant.pk, pk=999, store_authorization_id=1,
                          store_authorization=SimpleNamespace(store_id=store.pk))
    assert collection_sync._rotation_batch(
        job, {"market": "PH", "store_id": store.pk, "batch_size": 1,
              "shard_count": 1, "shard_index": 0}, 0,
    ) == ([missing.pk], [])
    draft = add("")
    draft.handle, draft.name = "", "@Valid_History"
    draft.save()
    invalid = add("")
    invalid.handle, invalid.name = "", "A Display Name"
    invalid.save()
    assert plan_market_rotation(tenant_id=tenant.pk, market="PH", priority_job=job,
                                missing_id_first=True) == [missing.pk, draft.pk]
    snapshot = TikTokCreatorProfileSnapshot.objects.get(influencer=done)
    snapshot.fetched_at = timezone.now() - timedelta(days=8)
    snapshot.save(update_fields=["fetched_at"])
    assert done.pk in plan_market_rotation(tenant_id=tenant.pk, market="PH")
    from apps.influencers.creator_api_snapshot import NAMESPACE
    scope = dict(tenant_id=tenant.pk, market="PH", priority_job=job, legacy_metrics=True)
    snapshot.username = done.handle
    snapshot.selection_region = "TH"
    snapshot.save(update_fields=["username", "selection_region"])
    assert plan_market_rotation(**scope) == []
    snapshot.selection_region = "PH"
    snapshot.save(update_fields=["selection_region"])
    assert plan_market_rotation(**scope) == [done.pk]
    profile = InfluencerProfile.objects.get(influencer=done)
    profile.historical_performance = {NAMESPACE: {"1": {}}}
    profile.save(update_fields=["historical_performance"])
    assert plan_market_rotation(**scope) == []
    assert done.pk in plan_market_rotation(tenant_id=tenant.pk, market="PH")


@pytest.mark.django_db
def test_video_priority_reserves_only_half_the_batch_and_preserves_regular_cursor(monkeypatch):
    tenant = Tenant.objects.create(code="priority", name="Priority")
    actor = CustomUser.objects.create_user(username="priority-actor", tenant=tenant, user_type="internal")
    platform = PlatformMaster.objects.create(tenant=tenant, code="tk", name="TikTok")
    store = StoreMaster.objects.create(tenant=tenant, platform=platform, code="shop", name="Shop", country_code="PH")
    config = PlatformIntegrationConfig.objects.create(
        tenant=tenant, platform="tiktok", account_alias="test", created_by=actor,
    )
    run_id = uuid4().hex
    saved_job = SyncJob.objects.create(
        tenant=tenant, integration_config=config, resource_type="creator_profile",
        status="running", lock_token=run_id, lock_expires_at=timezone.now() + timedelta(minutes=5),
    )
    run = SyncRun.objects.create(tenant=tenant, sync_job=saved_job, run_id=run_id, idempotency_key="priority")
    job = SimpleNamespace(tenant_id=tenant.pk, pk=saved_job.pk, store_authorization_id=1,
                          store_authorization=SimpleNamespace(store_id=store.pk))
    ids = []
    for i in range(3):
        creator = Influencer.objects.create(tenant=tenant, code=f"creator-{i}", name="Creator",
                                            handle=f"creator_{i}", platform="tiktok")
        InfluencerProfile.objects.create(tenant=tenant, influencer=creator,
                                         external_influencer_id=str(123+i), market="PH")
        ids.append(creator.pk)
        if i:
            TikTokShopVideo.objects.create(
                tenant=tenant, store=store, external_video_id=f"video-{i}", creator_username=creator.handle,
                creator_open_id=f"id_{i}" * 8, source_api="/analytics/202605/shop_videos/performance",
            )
    rotation = {"market": "PH", "batch_size": 2, "store_id": store.pk, "shard_count": 1, "shard_index": 0}
    assert collection_sync._rotation_batch(job, rotation, 0) == ([ids[1]], [ids[0]])
    adapter = object.__new__(collection_sync.TikTokCollectionAdapter)
    adapter.source_run = run
    adapter.actor = actor
    adapter.authorization = SimpleNamespace(store_id=store.pk)
    adapter.scope = {"collection_plan": {
        "units": [str(ids[1]), str(ids[0])], "rotation": {**rotation, "origin": 0}, "priority_count": 1,
    }}
    lookup = Mock(return_value={"status": "candidate", "reason": "identity_unverified"})
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.lookup_tiktok_creator", lookup)
    first = adapter.fetch_page(saved_job)
    assert adapter.fetch_page(saved_job)["receipt_id"] == first["receipt_id"]
    assert not SyncCursor.objects.filter(sync_job=saved_job).exists()
    adapter.fetch_page(saved_job, first["next_cursor"])
    assert SyncCursor.objects.get(sync_job=saved_job).cursor_value == str(ids[0])
    assert [call.kwargs["influencer_id"] for call in lookup.call_args_list] == [ids[1], ids[0]]
    assert collection_sync._rotation_batch(job, rotation, 0) == ([ids[2]], [ids[0]])
    missing = Influencer.objects.create(tenant=tenant, code="missing", name="Missing",
                                        handle="missing_numeric", platform="tiktok")
    InfluencerProfile.objects.create(tenant=tenant, influencer=missing, market="PH")
    CollectionUnitReceipt.objects.create(sync_run=run, unit_key=f"creator_profile:{missing.pk}",
                                        result={"reason": "rotation_candidate_no_longer_eligible"})
    assert collection_sync._rotation_batch(job, rotation, 0)[0][0] == missing.pk
    second_id = uuid4().hex
    saved_job.lock_token = second_id
    saved_job.save(update_fields=["lock_token"])
    adapter.source_run = SyncRun.objects.create(tenant=tenant, sync_job=saved_job, run_id=second_id,
                                               idempotency_key="missing-priority")
    adapter.scope = {"collection_plan": {"units": [str(missing.pk)], "rotation": {**rotation, "origin": 0},
                                          "priority_count": 1}}
    job.resource_type = "creator_profile"
    adapter.fetch_page(job)
    assert lookup.call_args.kwargs["influencer_id"] == missing.pk
    assert SyncCursor.objects.get(sync_job=saved_job).cursor_value == str(ids[0])
    CollectionUnitReceipt.objects.create(sync_run=adapter.source_run, unit_key="creator_profile:999999",
                                        result={"identity_status": "matched", "created": 1,
                                                "creator_api_metrics": {"avg_ec_live_uv": 0}})
    adapter.after_page_persist(job, {}, [])
    assert adapter.source_run.masked_log["collection_progress"]["api_metric_coverage"]["avg_ec_live_uv"] == 1
    assert adapter.source_run.masked_log["collection_progress"]["api_metric_coverage"]["gmv"] == 0
    creator = Influencer.objects.create(tenant=tenant, code="search-only", name="Creator",
                                        handle="search_only", platform="tiktok")
    InfluencerProfile.objects.create(tenant=tenant, influencer=creator, external_influencer_id="9999", market="PH")
    result = {"reason": "handle_only_unverified", "candidate_store_id": store.pk,
              "candidate": {"selection_region": "PH"}}
    receipt = CollectionUnitReceipt.objects.create(
        sync_run=run, unit_key=f"creator_profile:{creator.pk}", result=result,
    )
    candidates = {"tenant_id": tenant.pk, "market": "PH", "priority_job": job}
    assert plan_market_rotation(**candidates) == [ids[2], creator.pk]
    TikTokCreatorProfileSnapshot.objects.create(
        tenant=tenant, influencer=creator, store=store, fetched_by=actor, external_influencer_id="9999",
        username=creator.handle, selection_region="PH", identity_status="matched",
        fetched_at=timezone.now() - timedelta(days=8),
    )
    assert plan_market_rotation(**candidates, legacy_metrics=True) == []
    from apps.influencers.tiktok_creator_rotation import refresh_cursor_key
    window = SyncCursor.objects.create(
        tenant=tenant, sync_job=saved_job, cursor_key=refresh_cursor_key(store.pk, "PH", 1, 0),
        detail_state={"since": (timezone.now()-timedelta(days=1)).isoformat(), "ids": [creator.pk]},
    )
    old = TikTokCreatorProfileSnapshot.objects.get(influencer=creator)
    old.fetched_at = timezone.now() - timedelta(days=2)
    old.save(update_fields=["fetched_at"])
    assert plan_market_rotation(**candidates, refresh_only=True) == [creator.pk]
    old.fetched_at = timezone.now()
    old.save(update_fields=["fetched_at"])
    assert not plan_market_rotation(**candidates, refresh_only=True)
    window.detail_state["since"] = (timezone.now()-timedelta(days=91)).isoformat()
    window.save(update_fields=["detail_state"])
    assert not plan_market_rotation(**candidates, refresh_only=True)
    receipt.result = {**result, "candidate_store_id": store.pk + 1}
    receipt.save(update_fields=["result"])
    assert plan_market_rotation(**candidates) == [ids[2]]


@pytest.mark.django_db
def test_rotation_fences_each_receipt_and_next_run_selects_new_candidates(monkeypatch):
    tenant = Tenant.objects.create(code="rotation-job", name="Rotation job")
    actor = CustomUser.objects.create_user(username="rotation-job-actor", tenant=tenant, user_type="internal")
    config = PlatformIntegrationConfig.objects.create(
        tenant=tenant, platform="tiktok", account_alias="test", created_by=actor,
    )
    run_id = uuid4().hex
    job = SyncJob.objects.create(
        tenant=tenant, integration_config=config, resource_type="creator_profile", status="running",
        lock_token=run_id, lock_expires_at=timezone.now() + timedelta(minutes=5),
        sync_scope={"collection": {"actor_id": actor.pk,
                                   "market_rotation": {"batch_size": 2, "shard_count": 1, "shard_index": 0}}},
    )
    run = SyncRun.objects.create(tenant=tenant, sync_job=job, run_id=run_id, idempotency_key="first")
    ids = []
    for i in range(4):
        person = Influencer.objects.create(tenant=tenant, code=f"rotation-{i}", name=f"Creator {i}",
                                           handle=f"rotation_{i}", platform="tiktok")
        InfluencerProfile.objects.create(tenant=tenant, influencer=person, external_influencer_id=str(1230+i), market="PH")
        ids.append(person.pk)
    adapter = object.__new__(collection_sync.TikTokCollectionAdapter)
    adapter.source_run = run
    adapter.scope = {}
    adapter.authorization = SimpleNamespace(store_id=7, region="PH",
                                            store=SimpleNamespace(country_code="PH", timezone="Asia/Manila"))
    monkeypatch.setattr(collection_sync.ProductionReadonlyAdapter, "validate_configuration", lambda *args: None)
    monkeypatch.setattr("apps.integrations.creator_video_capability.require_collection_capability", lambda *args: None)
    monkeypatch.setattr(collection_sync, "allowed_countries", lambda *args: {"PH"})
    lookup = Mock(side_effect=[{"status": "candidate", "reason": "not_on_first_page"},
                               RuntimeError("shared cooldown"),
                               {"status": "candidate", "reason": "handle_only_unverified"}])
    monkeypatch.setattr("apps.influencers.tiktok_creator_lookup.lookup_tiktok_creator", lookup)

    adapter.validate_configuration(job)
    frozen = {"collection_plan": adapter.scope["collection_plan"]}
    assert frozen["collection_plan"]["units"] == [str(pk) for pk in ids[:2]]
    first = adapter.fetch_page(job)
    assert adapter.fetch_page(job)["receipt_id"] == first["receipt_id"]
    with pytest.raises(RuntimeError, match="shared cooldown"):
        adapter.fetch_page(job, first["next_cursor"])
    cursor = SyncCursor.objects.get(sync_job=job)
    assert int(cursor.cursor_value) == ids[0]

    job._frozen_sync_scope = frozen
    adapter.validate_configuration(job)
    assert not adapter.fetch_page(job, first["next_cursor"])["next_cursor"]
    assert CollectionUnitReceipt.objects.filter(sync_run=run).count() == 2
    cursor.refresh_from_db()
    assert int(cursor.cursor_value) == ids[1]
    assert [call.kwargs["influencer_id"] for call in lookup.call_args_list] == [ids[0], ids[1], ids[1]]

    del job._frozen_sync_scope
    adapter.validate_configuration(job)
    assert adapter.scope["collection_plan"]["units"] == [str(pk) for pk in ids[2:]]
    adapter.authorization.region = "MY"
    with pytest.raises(ValidationError, match="COLLECTION_ROTATION_MARKET_INVALID"):
        adapter.validate_configuration(job)
    adapter.authorization.store.country_code = "MY"
    with pytest.raises(PermissionDenied, match="COLLECTION_ROTATION_MARKET_SCOPE_REQUIRED"):
        adapter.validate_configuration(job)
