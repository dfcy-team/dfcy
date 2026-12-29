from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db.models.query import QuerySet
from django.utils import timezone
from rest_framework.test import APIClient

from apps.influencers.attribution import rule_version_for
from apps.influencers.models import AffiliateOrderSnapshot, BdOrderAttributionSnapshot, CreatorProductStyle
from apps.influencers.services import create_sample_fulfillment
from apps.influencers.settlement import SETTLED, TO_SETTLE
from apps.influencers.tests.test_creation_boundaries import _grant_all_scope, _records, _task

pytestmark = pytest.mark.django_db


@pytest.fixture
def sales():
    tenant, user, store, creator = _records("creator-market")
    creator.handle = "test_creator"
    creator.save()
    role = user.user_roles.get().role
    for perm in ("influencers.view", "influencers.fulfillment.manage", "influencers.fulfillment.view",
                 "influencers.outreach.view", "influencers.manage"):
        _grant_all_scope(role, perm)
    task = _task(user, store, creator, external_product_id="123456", target_count=5)
    sample, _ = create_sample_fulfillment(
        user=user, request_key="sales", item_payloads=[],
        validated_data=dict(store=store, influencer=creator, outreach_task=task,
                            external_product_id="123456", sample_order_no="123456789"),
    )

    def add(n, **overrides):
        values = dict(tenant=tenant, store=store, source="affiliate", source_row_key=str(n), row_hash=str(n),
                      data_time=timezone.now() - timedelta(days=2), shop_abbr=store.code, site="PH",
                      order_id=str(n), product_id="123456", product_name="Carpet", sku_id="SKU",
                      currency="PHP", quantity=2, estimated_commission_base="12.3400",
                      settlement_status=SETTLED, fully_returned="no", order_status="completed",
                      creator_username=creator.handle)
        fact = AffiliateOrderSnapshot.objects.create(**{**values, **overrides})
        BdOrderAttributionSnapshot.objects.create(
            tenant=tenant, order_snapshot=fact, sample_attribution=sample.bd_attribution_snapshot,
            owner=user, influencer=creator, store=store, order_id=fact.order_id, sku_id=fact.sku_id,
            product_id=fact.product_id, rule="strict", rule_version=rule_version_for("strict"),
        )

    client = APIClient()
    client.force_authenticate(user)
    return client, f"/api/internal/influencers/{creator.pk}/market-sales/", store, add, role


def test_grouped_sales(sales):
    client, url, store, add, _ = sales
    add(1)
    add(2, order_id="1")
    add(3, order_id="1", sku_id="SKU2")
    add(4, fully_returned="yes")
    add(5, settlement_status=TO_SETTLE)
    add(6, data_time=timezone.now() - timedelta(days=9))
    add(7, product_id="222", estimated_commission_base=None, payment_amount="100.00")
    response = client.get(url)
    assert response.status_code == 200, response.data
    first, second = response.data["data"]["products"]
    assert (first["market"], first["store"], first["quantity"], first["gmv"]) == ("PH", store.code, 4, "24.6800")
    assert second["gmv"] is None
    assert client.get(url, {"end_date": timezone.localdate(timezone=ZoneInfo("Asia/Shanghai"))}).status_code == 400
    assert client.get(url, {"start_date": "2020-01-01"}).status_code == 400


@timezone.override("UTC")
def test_beijing_day_includes_midnight_not_tomorrow(sales):
    client, url, _, add, _ = sales
    day = timezone.localdate() - timedelta(days=4)
    midnight = datetime.combine(day, time.min, tzinfo=ZoneInfo("Asia/Shanghai"))
    add(1, data_time=midnight - timedelta(seconds=1), quantity=1)
    add(2, data_time=midnight, quantity=2)
    add(3, data_time=midnight + timedelta(days=1, seconds=-1), quantity=4)
    add(4, data_time=midnight + timedelta(days=1), quantity=8)
    result = client.get(url, {"start_date": day, "end_date": day})
    assert result.data["data"]["products"][0]["quantity"] == 6


@timezone.override("UTC")
def test_default_period_uses_last_seven_beijing_days(sales, monkeypatch):
    client, url, _, _, _ = sales
    monkeypatch.setattr(timezone, "now", lambda: datetime.fromisoformat("2026-12-28T17:00:00+00:00"))
    result = client.get(url).data["data"]
    assert (result["start_date"], result["end_date"]) == ("2026-12-22", "2026-12-28")


def test_stale_attribution_cannot_expose_a_replaced_product(sales):
    client, url, store, add, _ = sales
    add(1)
    # An import was corrected before its attribution was refreshed.
    QuerySet.update(AffiliateOrderSnapshot.objects.filter(store=store), product_id="changed")
    assert client.get(url).data["data"]["products"] == []
    body = dict(store_id=store.pk, product_id="changed", style="测评", version=0)
    assert client.patch(url, body, format="json").status_code == 400
    assert not CreatorProductStyle.objects.exists()


def test_other_tenant_and_read_only_cannot_edit_style(sales):
    client, url, store, add, role = sales
    add(1)
    _, _, other_store, other_creator = _records("other-tenant")
    other_url = f"/api/internal/influencers/{other_creator.pk}/market-sales/"
    body = dict(store_id=store.pk, product_id="123456", style="开箱", version=0)
    assert client.get(other_url).status_code == 404
    assert client.patch(other_url, body, format="json").status_code == 404
    assert client.patch(url, {**body, "store_id": other_store.pk}, format="json").status_code == 400
    role.permissions.remove(role.permissions.get(code="influencers.manage"))
    assert client.get(url).status_code == 200
    assert client.patch(url, body, format="json").status_code == 403
    assert not CreatorProductStyle.objects.exists()


def test_bulk_sample_handles_are_exact(sales):
    client, _, _, _, _ = sales
    url = "/api/internal/influencers/sample-fulfillments/"
    query = {"creator_handles": "@TEST_creator,test_creator,test"}
    result = client.get(url, query)
    assert result.status_code == 200, result.data
    assert len(result.data["data"]["results"]) == 1
    assert result.data["data"]["unmatched_creator_handles"] == ["test"]
    assert client.get(url, {"creator_handles": ""}).status_code == 400
    assert client.get(url, {**query, "sample_order_nos": "123456789"}).status_code == 400


def test_style_scoped_and_versioned(sales):
    client, url, store, add, role = sales
    add(1)
    body = dict(store_id=store.pk, product_id="123456", style="开箱测评", version=0)
    assert client.patch(url, {**body, "product_id": "other"}, format="json").status_code == 400
    response = client.patch(url, body, format="json")
    assert response.status_code == 200, response.data
    assert client.patch(url, body, format="json").status_code == 400
    product = client.get(url).data["data"]["products"][0]
    assert product["style"] == body["style"] and product["version"] == 1
    assert client.patch(url, {**body, "style": "", "version": 1}, format="json").status_code == 200
    assert CreatorProductStyle.objects.get().style == ""
    role.permissions.clear()
    assert client.get(url).status_code == 403
    assert client.patch(url, body, format="json").status_code == 403
