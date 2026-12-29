from datetime import timedelta

import pytest
from django.db.models.query import QuerySet
from rest_framework.exceptions import ValidationError

from apps.accounts.models import CustomUser
from apps.influencers.models import SampleFulfillment
from apps.influencers.services import create_sample_fulfillment
from apps.influencers.sample_reconcile import reconcile_verified
from apps.influencers.tests.test_creation_boundaries import _grant_all_scope, _records, _task

pytestmark = pytest.mark.django_db


@pytest.fixture
def case():
    tenant, user, store, creator = _records("bd-claim")
    creator.handle = "known_creator"
    creator.save()
    _grant_all_scope(user.user_roles.get().role, "influencers.fulfillment.manage")
    task = _task(user, store, creator, external_product_id="123456", target_count=5)
    system = CustomUser.objects.create_user(tenant=tenant, username="tiktok_sample_system_import",
                                             user_type="internal", is_active=False)

    def create(key, order="123456789", imported=False):
        data = dict(store=store, influencer=creator, external_product_id="123456", sample_order_no=order)
        if imported:
            data.update(link_type="direct", source="tiktok_ph_free_sample_api")
        else:
            data["outreach_task"] = task
        row, created = create_sample_fulfillment(user=user, request_key=key, validated_data=data, item_payloads=[])
        if imported:
            QuerySet.update(SampleFulfillment.objects.filter(pk=row.pk), owner=system)
            snap = row.bd_attribution_snapshot
            snap.owner = system
            snap.save()
            row.refresh_from_db()
        return row, created

    return create, user, task, system


@pytest.mark.parametrize("order", ["123456789", ""])
def test_claim_retains_shipment_and_replays(case, order):
    create, user, task, system = case
    old, _ = create("import", imported=True)
    row, created = create("bd", order)
    assert not created and row.pk == old.pk and row.fulfillment_no == old.fulfillment_no
    assert row.sample_order_no == old.sample_order_no and row.shipped_at == old.shipped_at
    assert row.owner == user and row.outreach_task == task and row.type_no.startswith("DRJL")
    assert row.bd_attribution_snapshot.owner == user and row.source == old.source
    assert create("bd", order)[0].version == row.version
    assert create("retry", order)[0].version == row.version
    assert SampleFulfillment.objects.count() == 1


def test_ambiguous_no_order_and_mismatched_product(case):
    create, user, task, system = case
    create("import", imported=True)
    create("other", "987654321", True)
    with pytest.raises(ValidationError):
        create("bd", "")
    QuerySet.update(SampleFulfillment.objects.all(), external_product_id="other")
    with pytest.raises(ValidationError):
        create("bd")
    assert SampleFulfillment.objects.count() == 2


def test_different_bd_cannot_claim(case):
    create, user, task, system = case
    first, _ = create("first")
    QuerySet.update(SampleFulfillment.objects.filter(pk=first.pk), owner=system)
    with pytest.raises(ValidationError):
        create("bd")
    assert SampleFulfillment.objects.count() == 1


@pytest.mark.parametrize("has_deadline", [False, True])
def test_verified_warehouse_refresh(case, has_deadline):
    from apps.influencers.services import sample_video_overdue_days
    from apps.masterdata.models import WarehouseMaster
    from apps.products.models import ProductSKU, ProductSPU

    create, user, task, system = case
    row, _ = create("bd", "")
    tenant = user.tenant
    promised = row.sample_sent_at + timedelta(days=11) if has_deadline else None
    QuerySet.update(SampleFulfillment.objects.filter(pk=row.pk), video_deadline_at=promised)
    expected = promised or row.sample_sent_at + timedelta(days=sample_video_overdue_days(tenant.pk))
    wh = WarehouseMaster.objects.create(tenant=tenant, code="WH", name="PH", country_code="PH",
                                        warehouse_type="third_party")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU")
    kwargs = dict(tenant=tenant, store=row.store, creator=row.influencer, product=row.external_product_id,
                  order="998877", sent_at=row.sample_sent_at, shipped_at=row.sample_sent_at + timedelta(days=3), warehouse=wh,
                  checked=[({"sku": "SKU", "quantity": 2}, sku)], actor=system)
    assert reconcile_verified(**kwargs, apply=False) == "would_refresh_bd"
    assert reconcile_verified(**kwargs, apply=True) == "refreshed_bd"
    row.refresh_from_db()
    assert row.sample_order_no == "998877" and row.owner == user and row.status == "shipped"
    assert row.shipped_at == kwargs["shipped_at"]
    assert row.video_deadline_at == expected
    assert row.items.get().quantity == 2 and row.items.get().warehouse == wh
    assert row.bd_attribution_snapshot.sku_id == "SKU" and row.bd_attribution_snapshot.owner == user
    assert reconcile_verified(**kwargs, apply=True) == "bd_unchanged"
    kwargs["shipped_at"] += timedelta(days=1)
    assert reconcile_verified(**kwargs, apply=True) == "refreshed_bd"
    row.refresh_from_db()
    assert row.video_deadline_at == expected


def test_merge_archives_only_verified_pair_and_keeps_completed_video(case):
    from apps.masterdata.models import WarehouseMaster
    from apps.products.models import ProductSKU, ProductSPU
    from apps.influencers.models import VideoResult
    from apps.influencers.sample_reconcile import merge_reviewed_pair
    from django.utils import timezone

    create, user, task, system = case
    keep, _ = create("bd")
    old, _ = create("system", imported=True)
    tenant = user.tenant
    wh = WarehouseMaster.objects.create(tenant=tenant, code="WH", name="PH", country_code="PH",
                                        warehouse_type="third_party")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SPU")
    sku = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code="SKU")
    for row in (keep, old):
        row.items.create(tenant=tenant, warehouse=wh, sku=sku, requested_sku="SKU", quantity=1, site_code="PH")
    now = timezone.now()
    QuerySet.update(SampleFulfillment.objects.filter(pk=old.pk), status="completed", shipped_at=now, finalized_at=now)
    promised = keep.sample_sent_at + timedelta(days=9)
    QuerySet.update(SampleFulfillment.objects.filter(pk=keep.pk), status="shipped", shipped_at=now,
                    video_deadline_at=promised)
    video = VideoResult.objects.create(tenant=tenant, influencer=old.influencer, sample_fulfillment=old,
        content_type="video", platform="tiktok", external_content_id="v1", metric_date=now.date(), currency="PHP")
    user.is_superuser = True
    args = dict(actor=user, keep_no=keep.fulfillment_no, import_no=old.fulfillment_no,
                versions=(keep.version, old.version))
    assert merge_reviewed_pair(**args) == {"status": "completed", "videos": 1}
    assert SampleFulfillment.objects.filter(is_deleted=False).count() == 2
    with pytest.raises(ValidationError):
        merge_reviewed_pair(**dict(args, versions=(0, 0)), apply=True)
    result = merge_reviewed_pair(**args, apply=True)
    video.refresh_from_db()
    assert result.pk == keep.pk and result.owner == user and result.status == "completed"
    assert result.video_deadline_at == promised
    assert result.bd_attribution_snapshot.sample_status == "completed"
    assert video.sample_fulfillment == result and video.outreach_task == task
    assert SampleFulfillment.objects.filter(is_deleted=False).count() == 1
