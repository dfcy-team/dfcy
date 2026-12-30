from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.influencers import archive_gmv
from apps.influencers.archive_gmv import BEIJING, refresh_archive_gmv
from apps.influencers.models import (
    AffiliateImportState, AffiliateOrderSnapshot, ArchiveGmvSnapshot, ExchangeRate, Influencer,
    InfluencerProfile,
)
from apps.influencers.settlement import INELIGIBLE, SETTLED, TO_SETTLE

from apps.influencers.tests.test_creation_boundaries import _grant_all_scope, _records

pytestmark = pytest.mark.django_db


@pytest.fixture
def case():
    tenant, user, store, creator = _records("snapshot")
    creator.handle = "creator"
    creator.save()
    InfluencerProfile.objects.create(tenant=tenant, influencer=creator, historical_gmv=900)
    ExchangeRate.objects.create(
        tenant=tenant, created_by=user, base_currency="PHP", quote_currency="CNY",
        rate=Decimal("0.125"), effective_from=timezone.localdate() - timedelta(days=365), source="test",
    )
    return tenant, user, store, creator


def sale(case, key="a", **overrides):
    tenant, _, store, creator = case
    fields = dict(
        source="api", source_row_key=key, row_hash="x", data_time=timezone.now(),
        shop_abbr=store.code, site="PH", store=store, order_id="o", product_id="p", sku_id=key,
        currency="PHP", quantity=1, estimated_commission_base=80, fully_returned="no",
        settlement_status=SETTLED, order_status="COMPLETED", creator_username="@" + creator.handle,
    )
    return AffiliateOrderSnapshot.objects.create(tenant=tenant, **{**fields, **overrides})


def test_preview_multi_sku_and_replays(case):
    tenant, _, _, creator = case
    sale(case)
    sale(case, "b", settlement_status=TO_SETTLE)
    sale(case, "copy", source="csv", sku_id="b")
    call_command("refresh_archive_gmv", tenant_id=tenant.pk)
    assert not ArchiveGmvSnapshot.objects.exists()
    assert not AffiliateImportState.objects.exists()
    assert refresh_archive_gmv(tenant, dry_run=False)["mode"] == "full"
    snap = ArchiveGmvSnapshot.objects.get(influencer=creator)
    assert (snap.amount_cny, snap.order_count) == (20, 1)
    assert refresh_archive_gmv(tenant, dry_run=False)["changed"] == 0
    sale(case, "c", order_id="second")
    assert refresh_archive_gmv(tenant, dry_run=False)["mode"] == "delta"
    snap.refresh_from_db()
    assert (snap.amount_cny, snap.order_count) == (30, 2)
    assert InfluencerProfile.objects.get(influencer=creator).historical_gmv == 900


@pytest.mark.parametrize("field,value", [
    ("fully_returned", "yes"), ("settlement_status", INELIGIBLE), ("order_status", "CANCELLED"),
])
def test_partial_and_full_refunds_never_double_deduct(case, field, value, monkeypatch):
    tenant, _, store, creator = case
    row = sale(case)
    monkeypatch.setattr(archive_gmv, "_refunds", lambda _: {(store.pk, "o", "a", "PHP"): Decimal(24)})
    refresh_archive_gmv(tenant, dry_run=False)
    snap = ArchiveGmvSnapshot.objects.get(influencer=creator)
    assert snap.amount_cny == 7
    setattr(row, field, value)
    row.save()
    refresh_archive_gmv(tenant, dry_run=False)
    snap.refresh_from_db()
    assert (snap.amount_cny, snap.order_count) == (0, 0)


def test_unknown_amount_or_exchange_rate_preserves_last_verified_value(case):
    tenant, _, _, creator = case
    row = sale(case)
    refresh_archive_gmv(tenant, dry_run=False)
    row.currency = "THB"
    row.save()
    assert refresh_archive_gmv(tenant, dry_run=False)["incomplete"] == 1
    row.estimated_commission_base = None
    row.save()
    assert refresh_archive_gmv(tenant, dry_run=False)["incomplete"] == 1
    assert ArchiveGmvSnapshot.objects.get(influencer=creator).amount_cny == 10


def test_scheduled_only_after_initialization(case, settings, monkeypatch):
    from apps.influencers.tasks import dispatch_archive_gmv, refresh_archive_gmv_task

    tenant, _, _, _ = case
    sent = []
    monkeypatch.setattr(refresh_archive_gmv_task, "apply_async", lambda **kw: sent.append(kw))
    schedule = settings.CELERY_BEAT_SCHEDULE["dispatch-archive-gmv"]
    assert schedule["schedule"].minute == {0, 15, 30, 45}
    assert schedule["task"] == dispatch_archive_gmv.name
    dispatch_archive_gmv.run()
    assert not sent
    assert refresh_archive_gmv_task.run(tenant.pk)["status"] == "not_enrolled"
    refresh_archive_gmv(tenant, dry_run=False)
    sale(case)
    dispatch_archive_gmv.run()
    assert sent == [{"args": (tenant.pk,), "expires": 840}]
    assert refresh_archive_gmv_task.run(tenant.pk)["positive"] == 1


def test_refund_requires_completed_case_and_exact_sku(case):
    from apps.commerce.models import RefundReturn, RefundReturnItem
    from apps.sales_management.services import upsert_normalized_order
    from tests.test_commerce_models import NOW, order_payload, run_for

    tenant, _, store, creator = case
    _, order_run = run_for(tenant, "sales_order", "order", "tiktok")
    order = upsert_normalized_order(tenant=tenant, payload=order_payload(store), source_run=order_run)
    item = order.items.get()
    sale(case, order_id=order.external_order_id, sku_id=item.platform_variant_id)
    _, refund_run = run_for(tenant, "refund_return", "refund", "tiktok")
    refund = RefundReturn.objects.create(
        tenant=tenant, platform=store.platform, store=store, sales_order=order, source_run=refund_run,
        external_return_id="ret", external_refund_id="ref", case_type="refund_only",
        raw_status="PENDING", normalized_status="pending", requested_at_utc=NOW, updated_at_utc=NOW,
        currency="PHP", refund_amount=24, payload_hash="b" * 64,
    )
    RefundReturnItem.objects.create(
        refund_return=refund, sales_order_item=item, external_return_item_id="item",
        quantity=1, currency="PHP", refund_amount=24,
    )
    refresh_archive_gmv(tenant, dry_run=False)
    snap = ArchiveGmvSnapshot.objects.get(influencer=creator)
    assert snap.amount_cny == 10
    refund.normalized_status = "completed"
    refund.save()
    refresh_archive_gmv(tenant, dry_run=False)
    snap.refresh_from_db()
    assert snap.amount_cny == 7


def test_live_sort_matches_detail_and_no_access_leak(case):
    tenant, user, _, creator = case
    role = user.user_roles.get().role
    _grant_all_scope(role, "influencers.view")
    sale(case)
    second = Influencer.objects.create(tenant=tenant, platform="tiktok", code="two", name="Two", handle="other")
    InfluencerProfile.objects.create(tenant=tenant, influencer=second, historical_gmv=1)
    sale(case, "second", creator_username="other", estimated_commission_base=160)
    refresh_archive_gmv(tenant, dry_run=False)
    api = APIClient()
    api.force_authenticate(user)
    url = "/api/internal/influencers/"
    params = dict(gmv_snapshot="true", include_nickname_id="true", ordering="-profile__historical_gmv")
    rows = api.get(url, params).json()["data"]["results"]
    assert rows[0]["id"] == creator.pk and "archive_gmv" not in rows[0]
    for code in ("influencers.fulfillment.view", "influencers.outreach.view"):
        _grant_all_scope(role, code)
    rows = api.get(url, params).json()["data"]["results"]
    assert [r["id"] for r in rows] == [second.pk, creator.pk]
    assert rows[0]["archive_gmv"]["amount_cny"] == "20.0000"
    assert api.get(f"{url}{second.pk}/", params).json()["data"]["archive_gmv"] == rows[0]["archive_gmv"]
    params.update(ordering="profile__historical_gmv", page_size=1)
    assert api.get(url, params).json()["data"]["results"][0]["id"] == creator.pk
    creator.handle = "renamed"
    creator.save()
    assert api.get(f"{url}{creator.pk}/", params).json()["data"]["archive_gmv"] is None


def test_daily_monthly_isolation_and_rollback(case, monkeypatch):
    tenant, _, _, creator = case
    other, _, _, _ = _records("foreign")
    sale(case)
    now = timezone.now().astimezone(BEIJING).replace(day=2, hour=5)
    refresh_archive_gmv(tenant, dry_run=False, now=now)
    assert not ArchiveGmvSnapshot.objects.filter(influencer__tenant=other).exists()
    later = now.replace(hour=7)
    assert refresh_archive_gmv(tenant, dry_run=False, now=later)["mode"] == "rolling"
    assert refresh_archive_gmv(tenant, dry_run=False, now=later)["mode"] == "delta"
    following = later + timedelta(days=31)
    assert refresh_archive_gmv(tenant, dry_run=False, now=following)["mode"] == "full"
    sale(case, "b")
    def fail(*args, **kwargs):
        raise RuntimeError("simulated worker crash")
    monkeypatch.setattr(AffiliateImportState, "save", fail)
    with pytest.raises(RuntimeError):
        refresh_archive_gmv(tenant, full=True, dry_run=False, now=following + timedelta(hours=1))
    assert AffiliateImportState.objects.get(tenant=tenant).last_data_time == following
    assert ArchiveGmvSnapshot.objects.get(influencer=creator).amount_cny == 10
