import pytest
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.influencers.models import Influencer, InfluencerProfile, TikTokCreatorProfileSnapshot
from apps.masterdata.models import PlatformMaster, StoreMaster
from apps.tenants.models import Tenant

from apps.influencers.tiktok_creator_rotation import CreatorSearchEvidence, plan_market_rotation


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
