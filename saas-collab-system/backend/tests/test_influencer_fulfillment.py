import importlib
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.apps import apps as django_apps
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.models import BooleanField, Value
from django.db.models.query import QuerySet
from django.utils import timezone
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIClient

from apps.accounts.models import CustomUser
from apps.audit.models import OperationLog
from apps.influencers.models import (
    AffiliateOrderSnapshot,
    AffiliateOrderRevision,
    BdOrderAttributionSnapshot,
    BdSampleAttributionSnapshot,
    Influencer,
    InfluencerRestriction,
    OutreachTarget,
    OutreachTask,
    SampleFulfillment,
    SampleItem,
    SkuPriceSnapshot,
    StoreProductListing,
    VideoResult,
)
from apps.masterdata.models import PlatformMaster, StoreMaster, WarehouseMaster
from apps.permissions.models import DataScope, Permission, Role, UserRole
from apps.products.models import ProductCostVersion, ProductSKU, ProductSPU
from apps.tenants.models import Tenant
from apps.influencers.services import (
    _payload_hash,
    _purchase_cost_for_item,
    _purchase_cost_for_payload,
    create_outreach_task,
    create_sample_fulfillment,
    mark_overdue_sample_fulfillments,
    refresh_sample_fulfillment_video_status,
    restore_sample_fulfillment,
    add_outreach_target,
    soft_delete_sample_fulfillment,
    outreach_task_progress,
    soft_delete_outreach_target,
    transition_outreach_task,
    transition_sample_fulfillment,
    update_sample_fulfillment,
    update_outreach_target,
)
from apps.influencers.attribution import (
    affiliate_order_source_row_key,
    build_bd_performance,
    parse_decimal,
    refresh_order_attributions,
    rule_version_for,
)


pytestmark = pytest.mark.django_db


def platform_product(store, product_id="product-test", variant="variant-test", sku="HY193-RED"):
    from apps.listings.models import PlatformProductDetail
    return PlatformProductDetail.objects.create(
        tenant=store.tenant, platform=store.platform, store=store,
        platform_product_id=product_id, platform_variant_id=variant,
        platform_sku=sku, title="Synced carpet", source="tiktok_api",
    )


def test_outreach_canonical_product_query_create_edit_and_wrong_store():
    from apps.influencers.services import update_outreach_task
    tenant = Tenant.objects.create(name="Canonical", code="canonical")
    user, client = user_with_permissions(tenant, "canonical", "influencers.outreach.view", "influencers.outreach.manage")
    make_bd_owner(tenant, user)
    store = store_for(tenant, "canonical")
    wrong = store_for(tenant, "wrong")
    platform_product(store)
    platform_product(store, variant="second", sku="HY193-BLUE")
    response = client.get("/api/internal/influencers/outreach-product-match/", {"product_id": "product-test"})
    result = response.data["data"]
    assert result["unique"] is True
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["sku_prefixes"] == ["HY193"]
    payload = {"task_name": "Test task", "store": store, "owners": [user], "target_count": 1, "external_product_id": "product-test"}
    task = create_outreach_task(user=user, validated_data=payload)
    assert (task.product_name_snapshot, task.sku_prefix, task.product_match_source) == ("Synced carpet", "HY193", "tiktok_api")
    number = task.task_no
    platform_product(store, product_id="new-product", variant="third", sku="NEW-BLUE")
    task = update_outreach_task(user=user, task=task, expected_version=task.version, validated_data={"external_product_id": "new-product"})
    assert task.sku_prefix == "NEW" and task.task_no == number
    with pytest.raises(DRFValidationError):
        create_outreach_task(user=user, validated_data={**payload, "store": wrong})
    with pytest.raises(DRFValidationError):
        update_outreach_task(user=user, task=task, expected_version=task.version, validated_data={"store": wrong})
    with pytest.raises(DRFValidationError):
        create_outreach_task(user=user, validated_data={**payload, "sku_prefix": "FORGED"})


def test_outreach_canonical_product_multistore_tenant_and_permission_boundaries():
    tenant = Tenant.objects.create(name="Boundary", code="canonical-boundary")
    other = Tenant.objects.create(name="Other", code="canonical-other")
    _, client = user_with_permissions(tenant, "boundary", "influencers.outreach.view")
    stores = [store_for(tenant, "one"), store_for(tenant, "two")]
    hidden = store_for(other, "other")
    inactive = store_for(tenant, "inactive")
    inactive.status = "inactive"
    inactive.save()
    for store in stores + [hidden, inactive]:
        platform_product(store)
    result = client.get("/api/internal/influencers/outreach-product-match/", {"product_id": "product-test"}).data["data"]
    assert result["unique"] is False
    assert {item["store_id"] for item in result["candidates"]} == {store.pk for store in stores}
    _, restricted = user_with_permissions(tenant, "restricted", "influencers.outreach.view", scope=DataScope.ScopeType.OWN)
    assert restricted.get("/api/internal/influencers/outreach-product-match/", {"product_id": "product-test"}).status_code == 403


def test_outreach_canonical_product_takes_precedence_without_rewriting_history():
    from apps.influencers.services import _product_snapshot_fields
    tenant = Tenant.objects.create(name="Precedence", code="precedence")
    store = store_for(tenant, "precedence")
    StoreProductListing.objects.create(tenant=tenant, store=store, external_product_id="product-test", parent_sku="OLD", product_name="Old", site_code="PH", source="test")
    platform_product(store)
    result = _product_snapshot_fields(tenant=tenant, store=store, external_product_id="product-test", fallback_name="Untrusted")
    assert result["product_name_snapshot"] == "Synced carpet"
    assert result["sku_prefix"] == "HY193"
    assert StoreProductListing.objects.get(store=store).product_name == "Old"


def test_outreach_canonical_product_ambiguous_prefix_is_not_guessed():
    from apps.influencers.services import _product_snapshot_fields
    tenant = Tenant.objects.create(name="Prefixes", code="prefixes")
    store = store_for(tenant, "prefixes")
    platform_product(store)
    platform_product(store, variant="other", sku="OTHER-BLUE")
    result = _product_snapshot_fields(tenant=tenant, store=store, external_product_id="product-test", fallback_name="")
    assert result["sku_prefix"] == ""


def test_purchase_cost_matches_new_and_legacy_sku_without_crossing_tenants():
    tenant = Tenant.objects.create(name="Cost Tenant", code="cost-tenant")
    other_tenant = Tenant.objects.create(name="Other Cost Tenant", code="other-cost-tenant")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="COST-SPU", product_name="Cost Product")
    sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="101010004-blue-120X200CM",
        legacy_sku_code="DFYL003-B-B",
        purchase_price="27.1200",
    )
    other_spu = ProductSPU.objects.create(
        tenant=other_tenant, spu_code="OTHER-COST-SPU", product_name="Other Cost Product"
    )
    ProductSKU.objects.create(
        tenant=other_tenant,
        spu=other_spu,
        sku_code=sku.sku_code,
        legacy_sku_code=sku.legacy_sku_code,
        purchase_price="99.0000",
    )

    _, matched_new, new_status = _purchase_cost_for_item(tenant, "101010004-blue-120X200CM")
    _, matched_old, old_status = _purchase_cost_for_item(tenant, "dfyl003-b-b")

    assert matched_new == sku
    assert new_status == "matched_new_sku"
    assert matched_old == sku
    assert old_status == "matched_legacy_sku"
    assert str(matched_new.purchase_price) == "27.1200"

    normalized, selected, selected_status = _purchase_cost_for_payload(
        tenant, {"sku": sku, "requested_sku": None}
    )
    assert normalized == "101010004-BLUE-120X200CM"
    assert selected == sku
    assert selected_status == "matched_new_sku"

    with pytest.raises(DRFValidationError):
        _purchase_cost_for_payload(tenant, {"sku": sku, "requested_sku": "DIFFERENT-SKU"})

    sku.is_active = False
    sku.save(update_fields=["is_active"])
    with pytest.raises(DRFValidationError):
        _purchase_cost_for_payload(tenant, {"sku": sku, "requested_sku": sku.sku_code})


def user_with_permissions(tenant, username, *codes, scope=DataScope.ScopeType.ALL):
    user = CustomUser.objects.create_user(username=username, tenant=tenant, user_type=CustomUser.UserType.INTERNAL)
    role = Role.objects.create(tenant=tenant, code=f"role-{username}", name=username)
    for code in codes:
        permission, _ = Permission.objects.get_or_create(
            code=code,
            defaults={"name": code, "module": "influencers", "action": code.split(".", 1)[1]},
        )
        role.permissions.add(permission)
    UserRole.objects.create(tenant=tenant, user=user, role=role)
    DataScope.objects.create(tenant=tenant, role=role, scope_type=scope, config={})
    client = APIClient()
    client.force_authenticate(user)
    return user, client


def store_for(tenant, code):
    platform = PlatformMaster.objects.create(
        tenant=tenant,
        code=f"platform-{code}",
        name="TikTok Shop",
        platform_type=PlatformMaster.PlatformType.TIKTOK,
    )
    return StoreMaster.objects.create(
        tenant=tenant,
        platform=platform,
        code=code,
        name=code,
        country_code="PH",
        currency="PHP",
    )


def make_bd_owner(tenant, user):
    user.user_type = CustomUser.UserType.INTERNAL
    user.is_active = True
    user.save(update_fields=["user_type", "is_active"])
    role, _ = Role.objects.get_or_create(
        tenant=tenant,
        code="bd",
        defaults={"name": "BD", "status": Role.Status.ACTIVE},
    )
    if role.status != Role.Status.ACTIVE:
        role.status = Role.Status.ACTIVE
        role.save(update_fields=["status", "updated_at"])
    UserRole.objects.get_or_create(tenant=tenant, user=user, role=role)
    return user


def test_outreach_options_return_active_stores_and_bd_users_only():
    tenant = Tenant.objects.create(name="Options Tenant", code="options-tenant")
    _, client = user_with_permissions(
        tenant,
        "options-manager",
        "influencers.outreach.view",
        "influencers.outreach.manage",
    )
    store = store_for(tenant, "creator-store")
    bd_role = Role.objects.create(tenant=tenant, code="bd", name="BD")
    bd_user = CustomUser.objects.create_user(
        username="liyejun",
        full_name="李烨君",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    other_user = CustomUser.objects.create_user(
        username="not-bd",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    UserRole.objects.create(tenant=tenant, user=bd_user, role=bd_role)
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="creator-active",
        name="Active Creator",
        platform="tiktok",
        handle="active.creator",
    )
    Influencer.objects.create(
        tenant=tenant,
        code="creator-inactive",
        name="Inactive Creator",
        platform="tiktok",
        status=Influencer.Status.INACTIVE,
    )
    other_tenant = Tenant.objects.create(name="Other Options Tenant", code="other-options-tenant")
    Influencer.objects.create(
        tenant=other_tenant,
        code="creator-other",
        name="Other Creator",
        platform="tiktok",
    )

    response = client.get("/api/internal/influencers/outreach-task-options/")

    assert response.status_code == 200, response.data
    assert response.data["data"]["stores"] == [{
        "id": store.id,
        "name": store.name,
        "code": store.code,
        "country_code": "PH",
        "platform_name": "TikTok Shop",
    }]
    assert response.data["data"]["bd_users"] == [{
        "id": bd_user.id,
        "username": "liyejun",
        "full_name": "李烨君",
    }]
    assert other_user.id not in {item["id"] for item in response.data["data"]["bd_users"]}
    assert "influencers" not in response.data["data"]

    response_with_influencers = client.get(
        "/api/internal/influencers/outreach-task-options/",
        {"include_influencers": "true"},
    )
    assert response_with_influencers.status_code == 200
    assert response_with_influencers.data["data"]["influencers"] == [{
        "id": influencer.id,
        "code": "creator-active",
        "name": "Active Creator",
        "platform": "tiktok",
    }]

    invalid_priority = client.post("/api/internal/influencers/outreach-tasks/", {
        "task_no": "OPTIONS-BAD-PRIORITY",
        "task_name": "Reject invalid priority",
        "store": store.id,
        "owner": bd_user.id,
        "priority": "immediate",
        "target_count": 1,
    }, format="json")
    assert invalid_priority.status_code == 400

    rejected_owner = client.post("/api/internal/influencers/outreach-tasks/", {
        "task_no": "OPTIONS-NON-BD",
        "task_name": "Reject non-BD owner",
        "store": store.id,
        "owner": other_user.id,
        "target_count": 1,
    }, format="json")
    assert rejected_owner.status_code == 400

    store.status = "inactive"
    store.save(update_fields=["status"])
    rejected_store = client.post("/api/internal/influencers/outreach-tasks/", {
        "task_no": "OPTIONS-INACTIVE-STORE",
        "task_name": "Reject inactive store",
        "store": store.id,
        "owner": bd_user.id,
        "target_count": 1,
    }, format="json")
    assert rejected_store.status_code == 400


def test_outreach_product_match_groups_listings_by_store_and_returns_sku_prefixes():
    tenant = Tenant.objects.create(name="Product Match Tenant", code="product-match-tenant")
    _, client = user_with_permissions(tenant, "product-match-manager", "influencers.outreach.view")
    store = store_for(tenant, "matched-store")
    for site_code, parent_sku, external_sku in (("PH", "HY107", "HY107-RED"), ("PH-ALT", "", "HY107-BLUE")):
        listing = StoreProductListing.objects.create(
            tenant=tenant,
            store=store,
            external_product_id="1733134199243507606",
            parent_sku=parent_sku,
            product_name="Matched Product",
            site_code=site_code,
            source="test",
        )
        SkuPriceSnapshot.objects.create(
            tenant=tenant,
            listing=listing,
            external_sku=external_sku,
            currency="PHP",
            source="test",
        )

    response = client.get(
        "/api/internal/influencers/outreach-product-match/",
        {"product_id": "1733134199243507606"},
    )

    assert response.status_code == 200, response.data
    assert response.data["data"]["unique"] is True
    assert response.data["data"]["candidates"] == [{
        "store_id": store.id,
        "store_name": store.name,
        "store_code": store.code,
        "country_code": "PH",
        "product_name": "Matched Product",
        "sku_prefixes": ["HY107"],
    }]


def test_outreach_product_match_does_not_cross_tenants_or_auto_select_multiple_stores():
    tenant = Tenant.objects.create(name="Match Boundary Tenant", code="match-boundary-tenant")
    other_tenant = Tenant.objects.create(name="Other Match Tenant", code="other-match-tenant")
    _, client = user_with_permissions(tenant, "match-boundary-manager", "influencers.outreach.view")
    product_id = "1733134199243507606"
    for store in (store_for(tenant, "first-store"), store_for(tenant, "second-store")):
        StoreProductListing.objects.create(
            tenant=tenant,
            store=store,
            external_product_id=product_id,
            parent_sku=f"PREFIX-{store.code}",
            product_name="Tenant Product",
            site_code="PH",
            source="test",
        )
    other_store = store_for(other_tenant, "other-store")
    StoreProductListing.objects.create(
        tenant=other_tenant,
        store=other_store,
        external_product_id=product_id,
        parent_sku="OTHER",
        product_name="Other Tenant Product",
        site_code="PH",
        source="test",
    )

    response = client.get("/api/internal/influencers/outreach-product-match/", {"product_id": product_id})

    assert response.status_code == 200
    assert response.data["data"]["unique"] is False
    assert {candidate["store_id"] for candidate in response.data["data"]["candidates"]} == {
        store.id for store in StoreMaster.objects.filter(tenant=tenant)
    }
    assert other_store.id not in {
        candidate["store_id"] for candidate in response.data["data"]["candidates"]
    }


def base_records(tenant, user, suffix="a"):
    make_bd_owner(tenant, user)
    store = store_for(tenant, f"store-{suffix}")
    influencer = Influencer.objects.create(
        tenant=tenant,
        code=f"creator-{suffix}",
        name=f"Creator {suffix}",
        platform="tiktok",
    )
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_no": f"TASK-{suffix}",
            "influencer": influencer,
            "store": store,
            "owner": user,
        },
    )
    add_outreach_target(user=user, task=task, influencer=influencer)
    task.refresh_from_db()
    return store, influencer, task


def sample_warehouse(tenant, suffix):
    return WarehouseMaster.objects.create(
        tenant=tenant,
        code=f"sample-{suffix}",
        name=f"Sample warehouse {suffix}",
        country_code="PH",
        warehouse_type=WarehouseMaster.WarehouseType.THIRD_PARTY,
    )


@pytest.mark.parametrize("origin", ["pending", "in_progress"])
def test_outreach_pause_resumes_to_original_state(origin):
    tenant = Tenant.objects.create(name="Pause source", code="outreach-pause-source")
    user, client = user_with_permissions(
        tenant, "pause-source-user", "influencers.outreach.view", "influencers.outreach.manage",
    )
    _, _, task = base_records(tenant, user, "pause-source")
    url = f"/api/internal/influencers/outreach-tasks/{task.pk}/"

    def edit_status(status, expected_code=200):
        task.refresh_from_db()
        response = client.patch(url, {"status": status}, format="json", HTTP_IF_MATCH=f'"{task.version}"')
        assert response.status_code == expected_code, response.data
        task.refresh_from_db()
        return response

    if origin == "in_progress":
        edit_status(origin)
    start = task.started_at
    response = edit_status("paused")
    assert response.data["data"]["paused_from_pending"] is (origin == "pending")
    assert task.status == "paused"
    edit_status("in_progress" if origin == "pending" else "pending", 400)
    assert task.status == "paused"
    edit_status(origin)
    assert task.status == origin
    assert task.started_at == start and not task.paused_from_pending


def test_outreach_task_list_returns_existing_rows():
    tenant = Tenant.objects.create(name="Task list tenant", code="task-list-visible")
    user, client = user_with_permissions(
        tenant,
        "task-list-viewer",
        "influencers.outreach.view",
    )
    _, _, task = base_records(tenant, user, "visible")

    response = client.get(
        "/api/internal/influencers/outreach-tasks/",
        {"page": 1, "page_size": 20},
    )

    assert response.status_code == 200
    payload = response.data["data"]
    assert payload["count"] == 1
    assert [row["id"] for row in payload["results"]] == [task.id]


def test_recent_outreach_requirements_are_scoped_and_ordered_by_dispatch_time():
    tenant = Tenant.objects.create(name="Activity tenant", code="activity-tenant")
    user, client = user_with_permissions(tenant, "activity-reader", "influencers.outreach.view")
    store = store_for(tenant, "activity-store")
    now = timezone.now()

    def make(number, minutes, *, requirements="Show the product", priority="normal"):
        return OutreachTask.objects.create(
            tenant=tenant, task_no=number, store=store, owner=user, dispatcher=user,
            dispatch_time=now - timedelta(minutes=minutes), dispatch_requirements=requirements, priority=priority,
        )

    newest = make("LATEST", 1)
    QuerySet.update(OutreachTask.objects.filter(pk=newest.pk), status="paused")
    make("OLDER", 8)
    middle = make("MIDDLE", 3)
    third = make("THIRD", 5)
    deleted = make("DELETED", 0, priority="high")
    QuerySet.update(OutreachTask.objects.filter(pk=deleted.pk), is_deleted=True, deleted_at=now)
    make("EMPTY", 0, requirements="")
    urgent = make("URGENT", 0, requirements="", priority="urgent")
    high = [make(f"HIGH-{i}", i, requirements="", priority="high") for i in range(4)]
    foreign = Tenant.objects.create(name="Other activity tenant", code="other-activity-tenant")
    outsider = CustomUser.objects.create_user(username="other-activity-reader", tenant=foreign)
    OutreachTask.objects.create(
        tenant=foreign, task_no="FOREIGN", store=store_for(foreign, "foreign-activity-store"),
        owner=outsider, dispatcher=outsider, dispatch_time=now, dispatch_requirements="Private requirements", priority="urgent",
    )
    response = client.get("/api/internal/influencers/outreach-tasks/", {
        "recent_requirements": "true", "page": 2, "status": "completed", "include_deleted": "true",
    })
    assert response.status_code == 200
    rows = response.data["data"]["results"]
    assert [row["id"] for row in rows] == [newest.pk, middle.pk, third.pk]
    assert rows[0]["status"] == "paused"
    assert rows[0]["dispatch_requirements"] == "Show the product"
    priority_tasks = response.data["data"]["priority_tasks"]
    assert [row["id"] for row in priority_tasks["urgent"]] == [urgent.pk]
    assert [row["id"] for row in priority_tasks["high"]] == [task.pk for task in high[:3]]
    assert set(priority_tasks["high"][0]) == {"id", "task_no", "task_name"}


def test_outreach_dispatcher_and_priority_filters_run_before_pagination():
    tenant = Tenant.objects.create(name="Dispatcher tenant", code="dispatch-filter")
    viewer, client = user_with_permissions(tenant, "dispatch-viewer", "influencers.outreach.view")
    dispatcher = CustomUser.objects.create_user(username="target-dispatcher", full_name="Selected dispatcher", tenant=tenant)
    store = store_for(tenant, "dispatch-filter")
    statuses = ("completed", "cancelled", "in_progress", "pending")
    expected = {}
    for index, status in enumerate(statuses):
        task = OutreachTask.objects.create(tenant=tenant, task_no=f"OLDER-{index}", store=store,
                                           owner=viewer, dispatcher=dispatcher,
                                           priority="high" if status == "pending" else "normal")
        QuerySet.update(OutreachTask.objects.filter(pk=task.pk), status=status)
        expected[status] = task.pk
    for index in range(3):
        OutreachTask.objects.create(tenant=tenant, task_no=f"RECENT-{index}", store=store,
                                    owner=viewer, dispatcher=viewer)
    foreign = Tenant.objects.create(name="Other Dispatcher tenant", code="other-dispatch-filter")
    outsider = CustomUser.objects.create_user(username="foreign-dispatcher", tenant=foreign)
    OutreachTask.objects.create(tenant=foreign, task_no="FOREIGN", store=store_for(foreign, "foreign"),
                                owner=outsider, dispatcher=outsider)

    url = "/api/internal/influencers/outreach-tasks/"
    assert client.get(url, {"page_size": 2, "dispatcher": "bad"}).status_code == 400
    assert client.get(url, {"dispatcher": outsider.pk}).data["data"]["count"] == 0
    first, second = (
        client.get(url, {"page": page, "page_size": 2, "dispatcher": dispatcher.pk})
        for page in (1, 2)
    )
    assert first.status_code == second.status_code == 200
    payloads = [first.data["data"], second.data["data"]]
    assert [payload["count"] for payload in payloads] == [4, 4]
    assert {row["status"]: row["id"] for payload in payloads for row in payload["results"]} == expected
    filtered = client.get(url, {"dispatcher": dispatcher.pk, "normal_only": "true", "status": "completed"})
    assert [row["id"] for row in filtered.data["data"]["results"]] == [expected["completed"]]
    normal = client.get(url, {"dispatcher": dispatcher.pk, "normal_only": "true"})
    assert normal.data["data"]["count"] == 3
    options = client.get("/api/internal/influencers/outreach-task-options/").data["data"]["dispatchers"]
    assert {row["id"] for row in options} == {viewer.pk, dispatcher.pk}
    assert {"id": dispatcher.pk, "name": "Selected dispatcher"} in options
def test_outreach_multiselect_intersection_before_pagination():
    tenant = Tenant.objects.create(name="Multi", code="task-multi")
    user, client = user_with_permissions(tenant, "multi-viewer", "influencers.outreach.view")
    a, _, first = base_records(tenant, user, "multi-a")
    b, creator, second = base_records(tenant, user, "multi-b")
    base_records(tenant, user, "multi-c")
    extra = create_outreach_task(user=user, validated_data={
        "task_no": "TASK-multi-extra", "influencer": creator, "store": b, "owner": user,
    })
    # Exercise existing persisted states independently of transition permissions.
    from django.db import connection
    with connection.cursor() as cursor:
        for task, status in [(first, "pending"), (second, "completed"), (extra, "cancelled")]:
            cursor.execute(f"UPDATE {connection.ops.quote_name(OutreachTask._meta.db_table)} SET status=%s WHERE id=%s", [status, task.pk])
    url = "/api/internal/influencers/outreach-tasks/"
    params = {"status": "pending,completed", "store": f"{a.pk},{b.pk}", "page_size": 1}
    pages = [client.get(url, {**params, "page": page}).data["data"] for page in (1, 2)]
    assert all(page["count"] == 2 for page in pages)
    assert {page["results"][0]["id"] for page in pages} == {first.pk, second.pk}
    assert client.get(url, {"store": str(b.pk), "status": "completed"}).data["data"]["count"] == 1
    assert client.get(url).data["data"]["count"] == 4
    assert client.get(url, {"store": "1,abc"}).status_code == 400


def test_sample_pricing_data_migration_backfills_historical_values():
    tenant = Tenant.objects.create(name="Backfill Tenant", code="backfill-tenant")
    user = CustomUser.objects.create_user(username="backfill-user", tenant=tenant)
    _, _, task = base_records(tenant, user, "backfill")
    warehouse = sample_warehouse(tenant, "backfill")
    target = OutreachTarget.objects.get(task=task, is_deleted=False)
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="backfill-request",
        validated_data={
            "fulfillment_no": "BACKFILL-SAMPLE",
            "outreach_task": task,
            "outreach_target": target,
        },
        item_payloads=[{
            "site_code": "PH",
            "requested_sku": "HISTORICAL-SKU",
            "warehouse": warehouse,
            "quantity": 2,
        }],
    )
    QuerySet.update(
        SampleItem.objects.filter(fulfillment=fulfillment),
        unit_price="10.0000",
        unit_cost="4.0000",
        sales_amount=None,
        cost_amount=None,
    )
    QuerySet.update(
        SampleFulfillment.objects.filter(pk=fulfillment.pk),
        sku_quantity=0,
        sales_amount=None,
        calculated_cost=None,
        pricing_status="pending",
    )

    migration = importlib.import_module("apps.influencers.migrations.0006_backfill_sample_pricing")
    migration.backfill_sample_pricing(django_apps, None)

    fulfillment.refresh_from_db()
    item = SampleItem.objects.get(fulfillment=fulfillment)
    assert fulfillment.sku_quantity == 2
    assert fulfillment.sales_amount == 20
    assert fulfillment.calculated_cost == 8
    assert fulfillment.pricing_status == "full"
    assert item.sales_amount == 20
    assert item.cost_amount == 8


def test_outreach_external_id_allows_multiple_nulls_but_rejects_duplicates():
    tenant = Tenant.objects.create(name="Tenant", code="outreach-external-id")
    user = CustomUser.objects.create_user(username="external-id-user", tenant=tenant)
    make_bd_owner(tenant, user)
    store = store_for(tenant, "external-id-store")
    influencer = Influencer.objects.create(tenant=tenant, code="external-id-creator", name="Creator", platform="tiktok")

    for number in (1, 2):
        create_outreach_task(
            user=user,
            validated_data={
                "task_no": f"NULL-EXT-{number}",
                "influencer": influencer,
                "store": store,
                "owner": user,
                "source": "manual",
                "external_id": None,
            },
        )

    create_outreach_task(
        user=user,
        validated_data={
            "task_no": "EXT-1",
            "influencer": influencer,
            "store": store,
            "owner": user,
            "source": "feishu",
            "external_id": "record-1",
        },
    )
    with pytest.raises(DRFValidationError):
        create_outreach_task(
            user=user,
            validated_data={
                "task_no": "EXT-2",
                "influencer": influencer,
                "store": store,
                "owner": user,
                "source": "feishu",
                "external_id": "record-1",
            },
        )


def test_outreach_rejects_cross_tenant_relations():
    tenant_a = Tenant.objects.create(name="A", code="influencer-a")
    tenant_b = Tenant.objects.create(name="B", code="influencer-b")
    user, client = user_with_permissions(tenant_a, "manager-a", "influencers.outreach.manage")
    foreign_store = store_for(tenant_b, "foreign-store")
    foreign_influencer = Influencer.objects.create(tenant=tenant_b, code="foreign", name="Foreign", platform="tiktok")

    response = client.post(
        "/api/internal/influencers/outreach-tasks/",
        {
            "task_no": "CROSS-1",
            "influencer": foreign_influencer.pk,
            "store": foreign_store.pk,
            "owner": user.pk,
        },
        format="json",
    )

    assert response.status_code == 400
    assert OutreachTask.objects.filter(task_no="CROSS-1").exists() is False


def test_non_all_scope_is_denied_even_with_permission():
    tenant = Tenant.objects.create(name="Tenant", code="influencer-own-scope")
    _, client = user_with_permissions(
        tenant,
        "own-scope-user",
        "influencers.outreach.view",
        scope=DataScope.ScopeType.OWN,
    )

    assert client.get("/api/internal/influencers/outreach-tasks/").status_code == 403


def test_sample_fulfillment_list_orders_newest_created_first():
    tenant = Tenant.objects.create(name="Tenant", code="sample-created-order")
    user, client = user_with_permissions(
        tenant,
        "sample-order-user",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-order")
    payload = {
        "outreach_task": task.pk,
        "influencer": influencer.pk,
        "store": store.pk,
        "owner": user.pk,
        "items": [],
    }

    for number in ("SAMPLE-OLDER", "SAMPLE-NEWER"):
        response = client.post(
            "/api/internal/influencers/sample-fulfillments/",
            {**payload, "fulfillment_no": number},
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"sample-order-{number}",
        )
        assert response.status_code == 201

    response = client.get("/api/internal/influencers/sample-fulfillments/")

    assert response.status_code == 200
    assert [row["fulfillment_no"] for row in response.data["data"]["results"]] == [
        "SAMPLE-NEWER",
        "SAMPLE-OLDER",
    ]


def test_sample_fulfillment_list_searches_outreach_task_number_and_name():
    tenant = Tenant.objects.create(name="Tenant", code="sample-task-search")
    user, client = user_with_permissions(
        tenant,
        "sample-task-search-user",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-task-search")
    task.task_name = "September TK3PH Tablecloth"
    task.save(update_fields=["task_name", "updated_at"])
    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-TASK-SEARCH",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-task-search",
    )
    assert response.status_code == 201

    by_number = client.get(
        "/api/internal/influencers/sample-fulfillments/",
        {"search": task.task_no.lower()},
    )
    by_name = client.get(
        "/api/internal/influencers/sample-fulfillments/",
        {"search": "tk3ph tablecloth"},
    )

    assert by_number.status_code == 200
    assert [row["fulfillment_no"] for row in by_number.data["data"]["results"]] == ["SAMPLE-TASK-SEARCH"]
    assert by_name.status_code == 200
    assert [row["fulfillment_no"] for row in by_name.data["data"]["results"]] == ["SAMPLE-TASK-SEARCH"]


def test_sample_fulfillment_list_filters_by_owner_and_options_are_tenant_scoped():
    tenant = Tenant.objects.create(name="Tenant", code="sample-owner-filter")
    other_tenant = Tenant.objects.create(name="Other", code="sample-owner-filter-other")
    user, client = user_with_permissions(
        tenant,
        "sample-owner-a",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    other_owner = CustomUser.objects.create_user(
        username="sample-owner-b",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    foreign_owner = CustomUser.objects.create_user(
        username="sample-owner-foreign",
        tenant=other_tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    store, influencer, task = base_records(tenant, user, "sample-owner")
    other_store, other_influencer, other_task = base_records(
        tenant,
        other_owner,
        "sample-owner-b",
    )

    for owner, number, sample_store, sample_influencer, sample_task in (
        (user, "SAMPLE-OWNER-A", store, influencer, task),
        (other_owner, "SAMPLE-OWNER-B", other_store, other_influencer, other_task),
    ):
        response = client.post(
            "/api/internal/influencers/sample-fulfillments/",
            {
                "fulfillment_no": number,
                "outreach_task": sample_task.pk,
                "influencer": sample_influencer.pk,
                "store": sample_store.pk,
                "owner": owner.pk,
                "items": [],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"sample-owner-{owner.pk}",
        )
        assert response.status_code == 201

    url = "/api/internal/influencers/sample-fulfillments/"
    statuses = "pending,completed"
    stores = f"{store.pk},{other_store.pk}"
    for page in (1, 2):
        result = client.get(url, {"store": stores, "status": statuses, "page_size": 1, "page": page})
        assert result.status_code == 200
        assert result.data["data"]["count"] == 2
        assert len(result.data["data"]["results"]) == 1
    assert client.get(url, {"store": str(store.pk), "status": statuses}).data["data"]["count"] == 1
    assert client.get(url, {"store": stores, "status": "cancelled,completed"}).data["data"]["count"] == 0
    assert client.get(url, {"store": "1,x"}).status_code == 400
    assert client.get(url, {"status": "pending,unknown"}).status_code == 400
    filtered = client.get(
        "/api/internal/influencers/sample-fulfillments/",
        {"owner": other_owner.pk},
    )
    invalid = client.get(
        "/api/internal/influencers/sample-fulfillments/",
        {"owner": "invalid"},
    )
    options = client.get("/api/internal/influencers/sample-fulfillment-options/")

    assert filtered.status_code == 200
    assert [row["fulfillment_no"] for row in filtered.data["data"]["results"]] == ["SAMPLE-OWNER-B"]
    combined = client.get(url, {"owner": f" {user.pk}, {other_owner.pk},{user.pk},{foreign_owner.pk} ", "page_size": 1})
    assert combined.status_code == 200
    assert combined.data["data"]["count"] == 2
    assert len(combined.data["data"]["results"]) == 1
    assert client.get(url, {"owner": foreign_owner.pk}).data["data"]["count"] == 0
    for invalid_owner in (f"{user.pk},", f"{user.pk},-2", f"{user.pk},１２", f"{user.pk},9223372036854775808"):
        assert client.get(url, {"owner": invalid_owner}).status_code == 400
    assert client.get(url, {"owner": str(user.pk)}).data["data"]["count"] == 1
    assert invalid.status_code == 400
    assert options.status_code == 200
    assert {owner["id"] for owner in options.data["data"]["owners"]} == {user.pk, other_owner.pk}
    assert foreign_owner.pk not in {owner["id"] for owner in options.data["data"]["owners"]}


def test_sample_creation_is_idempotent_and_cost_miss_does_not_block():
    tenant = Tenant.objects.create(name="Tenant", code="sample-idempotent")
    user, client = user_with_permissions(tenant, "sample-manager", "influencers.fulfillment.manage")
    store, influencer, task = base_records(tenant, user, "idem")
    warehouse = sample_warehouse(tenant, "idem")
    payload = {
        "fulfillment_no": "SAMPLE-1",
        "outreach_task": task.pk,
        "influencer": influencer.pk,
        "store": store.pk,
        "owner": user.pk,
        "items": [{
            "site_code": "PH",
            "requested_sku": "UNKNOWN-SKU",
            "warehouse": warehouse.pk,
            "quantity": 1,
        }],
    }

    first = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-key-1",
    )
    second = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-key-1",
    )

    assert first.status_code == 201, first.data
    assert second.status_code == 200, second.data
    assert first.data["data"]["id"] == second.data["data"]["id"]
    for field in (
        "unit_price",
        "currency",
        "sales_amount",
        "price_match_status",
        "price_source",
        "price_snapshot_at",
    ):
        assert field not in first.data["data"]
        assert field not in first.data["data"]["items"][0]
    assert SampleFulfillment.objects.count() == 1

    conflicting_payload = {**payload, "fulfillment_no": "SAMPLE-OTHER"}
    conflict = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        conflicting_payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-key-1",
    )
    assert conflict.status_code == 409
    assert SampleFulfillment.objects.count() == 1


def test_workflow_models_require_audited_state_machine_writes_and_stale_versions_are_rejected():
    tenant = Tenant.objects.create(name="Tenant", code="state-machine-guard")
    user, client = user_with_permissions(
        tenant,
        "state-machine-user",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "guard")

    with pytest.raises(DjangoValidationError):
        OutreachTask.objects.create(
            tenant=tenant,
            task_no="ILLEGAL-TERMINAL-CREATE",
            influencer=influencer,
            store=store,
            dispatcher=user,
            owner=user,
            status=OutreachTask.Status.COMPLETED,
        )

    task.status = OutreachTask.Status.IN_PROGRESS
    with pytest.raises(DjangoValidationError):
        task.save()
    task.refresh_from_db()
    task.status = OutreachTask.Status.IN_PROGRESS
    with pytest.raises(DjangoValidationError):
        task.save(update_fields=["status"])
    with pytest.raises(DjangoValidationError):
        task.save_base()
    task.refresh_from_db()

    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "GUARD-SAMPLE",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="guard-sample-key",
    )
    assert response.status_code == 201
    fulfillment = SampleFulfillment.objects.get(pk=response.data["data"]["id"])
    fulfillment.status = SampleFulfillment.Status.PROCESSING
    with pytest.raises(DjangoValidationError):
        fulfillment.save()
    fulfillment.refresh_from_db()
    fulfillment.status = SampleFulfillment.Status.PROCESSING
    with pytest.raises(DjangoValidationError):
        fulfillment.save(update_fields=["status"])
    fulfillment.refresh_from_db()

    first_view = OutreachTask.objects.get(pk=task.pk)
    stale_view = OutreachTask.objects.get(pk=task.pk)
    transition_outreach_task(
        user=user,
        task=first_view,
        status=OutreachTask.Status.IN_PROGRESS,
        expected_version=1,
    )
    with pytest.raises(DRFValidationError) as stale_error:
        transition_outreach_task(
            user=user,
            task=stale_view,
            status=OutreachTask.Status.CANCELLED,
            expected_version=1,
        )
    assert stale_error.value.get_codes() == {"version": "conflict"}

    transition_sample_fulfillment(
        user=user,
        fulfillment=fulfillment,
        status=SampleFulfillment.Status.PROCESSING,
        expected_version=1,
    )
    assert fulfillment.status_events.filter(to_status=SampleFulfillment.Status.PROCESSING).exists()
    assert OperationLog.objects.filter(tenant=tenant, action="outreach_status", object_id=str(task.pk)).exists()
    assert OperationLog.objects.filter(tenant=tenant, action="sample_status", object_id=str(fulfillment.pk)).exists()


def test_fulfillment_requires_matching_task_store_and_influencer_under_model_and_service_checks():
    tenant = Tenant.objects.create(name="Tenant", code="task-relation-check")
    user, client = user_with_permissions(tenant, "task-relation-user", "influencers.fulfillment.manage")
    store_a, influencer_a, task_a = base_records(tenant, user, "relation-a")
    store_b, influencer_b, _ = base_records(tenant, user, "relation-b")

    mismatched_influencer = SampleFulfillment(
        tenant=tenant,
        fulfillment_no="MODEL-BAD-INFLUENCER",
        request_key="model-bad-influencer",
        request_hash="hash",
        outreach_task=task_a,
        influencer=influencer_b,
        store=store_a,
        owner=user,
    )
    with pytest.raises(DjangoValidationError):
        mismatched_influencer.full_clean()


    mismatched_store = SampleFulfillment(
        tenant=tenant,
        fulfillment_no="MODEL-BAD-STORE",
        request_key="model-bad-store",
        request_hash="hash",
        outreach_task=task_a,
        influencer=influencer_a,
        store=store_b,
        owner=user,
    )
    with pytest.raises(DjangoValidationError):
        mismatched_store.full_clean()

    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SERVICE-BAD-STORE",
            "outreach_task": task_a.pk,
            "influencer": influencer_a.pk,
            "store": store_b.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="service-bad-store",
    )
    assert response.status_code == 400
    assert not SampleFulfillment.objects.filter(fulfillment_no="SERVICE-BAD-STORE").exists()


def test_idempotency_hash_uses_relation_primary_keys_and_scalar_values():
    tenant = Tenant.objects.create(name="Tenant", code="canonical-hash")
    user = CustomUser.objects.create_user(username="canonical-hash-user", tenant=tenant)
    influencer = Influencer.objects.create(tenant=tenant, code="canonical-creator", name="Creator", platform="tiktok")

    assert _payload_hash({"influencer": influencer, "owner": user, "items": [{"quantity": 1}]}) == _payload_hash(
        {"influencer": influencer.pk, "owner": user.pk, "items": [{"quantity": 1}]}
    )


def test_fulfillment_number_race_is_reported_as_a_domain_conflict(monkeypatch):
    tenant = Tenant.objects.create(name="Tenant", code="fulfillment-number-race")
    user = CustomUser.objects.create_user(username="fulfillment-race-user", tenant=tenant)
    store, influencer, task = base_records(tenant, user, "fulfillment-race")
    existing, _ = create_sample_fulfillment(
        user=user,
        request_key="winner-key",
        validated_data={
            "fulfillment_no": "RACE-FULFILLMENT",
            "outreach_task": task,
            "influencer": influencer,
            "store": store,
            "owner": user,
        },
        item_payloads=[],
    )
    assert existing.fulfillment_no == "RACE-FULFILLMENT"

    import apps.influencers.services as influencer_services

    monkeypatch.setattr(influencer_services, "_save", lambda instance: (_ for _ in ()).throw(IntegrityError("race")))
    with pytest.raises(DRFValidationError) as error:
        create_sample_fulfillment(
            user=user,
            request_key="loser-key",
            validated_data={
                "fulfillment_no": "RACE-FULFILLMENT",
                "outreach_task": task,
                "influencer": influencer,
                "store": store,
                "owner": user,
            },
            item_payloads=[],
        )
    assert error.value.get_codes() == {"fulfillment_no": "conflict"}


def test_fulfillment_number_domain_conflict_maps_to_http_409(monkeypatch):
    tenant = Tenant.objects.create(name="Tenant", code="fulfillment-number-http-conflict")
    user, client = user_with_permissions(tenant, "fulfillment-http-user", "influencers.fulfillment.manage")
    store, influencer, task = base_records(tenant, user, "fulfillment-http")

    import apps.influencers.views as influencer_views

    def raise_number_conflict(**kwargs):
        raise DRFValidationError({"fulfillment_no": "Fulfillment number already exists."}, code="conflict")

    monkeypatch.setattr(influencer_views, "create_sample_fulfillment", raise_number_conflict)
    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "HTTP-CONFLICT",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="http-conflict-key",
    )
    assert response.status_code == 409


def test_requested_sku_nullable_migration_is_explicitly_irreversible():
    migration = importlib.import_module(
        "apps.influencers.migrations.0003_sampleitem_requested_sku_nullable"
    )
    with pytest.raises(IrreversibleError, match="forward fix or restore a backup"):
        migration.block_reverse(None, None)


def test_blacklisted_influencer_cannot_receive_sample():
    tenant = Tenant.objects.create(name="Tenant", code="sample-blacklist")
    user, client = user_with_permissions(tenant, "blacklist-manager", "influencers.fulfillment.manage")
    store, influencer, task = base_records(tenant, user, "blacklist")
    InfluencerRestriction.objects.create(
        tenant=tenant,
        influencer=influencer,
        is_blacklisted=True,
        reason="risk",
        created_by=user,
    )

    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-BLOCKED",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-blacklisted",
    )

    assert response.status_code == 400
    assert SampleFulfillment.objects.filter(fulfillment_no="SAMPLE-BLOCKED").exists() is False


def test_batch_sample_cost_versions_match_single_lookup(django_assert_num_queries):
    from apps.influencers.sample_costs import confirmed_sample_cost_for, confirmed_sample_costs_for

    tenant = Tenant.objects.create(name="Batch cost", code="batch-cost")
    user, _ = user_with_permissions(tenant, "batch-cost-user", "influencers.fulfillment.manage")
    warehouse = sample_warehouse(tenant, "batch-cost")
    other = Tenant.objects.create(name="Other batch cost", code="other-batch-cost")
    other_warehouse = sample_warehouse(other, "batch-cost-other")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="BATCH", product_name="Batch")
    skus = [ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code=f"BATCH-{i}") for i in range(3)]
    now = timezone.now()
    for sku in skus[:2]:
        for number, future, closed in [(1, False, False), (2, False, True), (3, True, False)]:
            ProductCostVersion.objects.create(
                tenant=tenant, sku=sku, warehouse=warehouse, version_no=number,
                status=ProductCostVersion.Status.CONFIRMED,
                source=ProductCostVersion.Source.MANUAL, currency="CNY",
                confirmed_cost=Decimal(number), created_by=user,
                effective_from=now + timedelta(days=1) if future else now - timedelta(days=2),
                effective_to=now - timedelta(days=1) if closed else None,
            )
    pairs = [(sku, warehouse) for sku in skus] + [(skus[0], other_warehouse)]
    expected = [confirmed_sample_cost_for(tenant=tenant, sku=s, warehouse=w, as_of=now)
                for s, w in pairs]
    with django_assert_num_queries(1):
        versions = confirmed_sample_costs_for(tenant=tenant, pairs=pairs, as_of=now)
    with django_assert_num_queries(0):
        actual = [confirmed_sample_cost_for(tenant=tenant, sku=s, warehouse=w, as_of=now, versions=versions)
                  for s, w in pairs]
    assert actual == expected
    assert actual[0][0].version_no == 1
    assert actual[2:] == [(None, ""), (None, "")]


def test_sample_create_and_edit_use_confirmed_cost_and_refresh_bd_cost_only(monkeypatch):
    tenant = Tenant.objects.create(name="Tenant", code="sample-cost-only")
    user, client = user_with_permissions(
        tenant,
        "cost-only-manager",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "cost-only")
    warehouse = sample_warehouse(tenant, "cost-only")
    spu = ProductSPU.objects.create(tenant=tenant, spu_code="SAMPLE-COST-SPU", product_name="Sample product")
    first_sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SAMPLE-COST-A",
        purchase_price="4.0000",
    )
    second_sku = ProductSKU.objects.create(
        tenant=tenant,
        spu=spu,
        sku_code="SAMPLE-COST-B",
        purchase_price="3.0000",
    )
    effective_from = timezone.now() - timedelta(days=1)
    ProductCostVersion.objects.create(
        tenant=tenant,
        sku=first_sku,
        warehouse=warehouse,
        version_no=1,
        status=ProductCostVersion.Status.CONFIRMED,
        source=ProductCostVersion.Source.MANUAL,
        currency="CNY",
        confirmed_cost="4.0000",
        effective_from=effective_from,
        created_by=user,
    )
    ProductCostVersion.objects.create(
        tenant=tenant,
        sku=second_sku,
        warehouse=warehouse,
        version_no=1,
        status=ProductCostVersion.Status.CONFIRMED,
        source=ProductCostVersion.Source.MANUAL,
        currency="CNY",
        confirmed_cost="3.0000",
        effective_from=effective_from,
        created_by=user,
    )
    listing = StoreProductListing.objects.create(
        tenant=tenant,
        store=store,
        external_product_id="SAMPLE-COST-PRODUCT",
        product_name="Sample cost product",
        site_code="PH",
        source="test",
    )
    SkuPriceSnapshot.objects.create(
        tenant=tenant,
        listing=listing,
        external_sku=first_sku.sku_code,
        effective_price="99.0000",
        currency="PHP",
        source="test",
    )
    SkuPriceSnapshot.objects.create(
        tenant=tenant,
        listing=listing,
        external_sku=second_sku.sku_code,
        effective_price="77.0000",
        currency="PHP",
        source="test",
    )
    price_fields = (
        "unit_price",
        "currency",
        "sales_amount",
        "price_match_status",
        "price_source",
        "price_snapshot_at",
    )

    def fail_price_lookup(*args, **kwargs):
        raise AssertionError("sample fulfillment must not query sales price snapshots")

    monkeypatch.setattr(SkuPriceSnapshot.objects, "get_queryset", fail_price_lookup)

    created = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-COST-ONLY",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [
                {
                    "site_code": "PH",
                    "external_product_id": "SAMPLE-COST-PRODUCT",
                    "requested_sku": first_sku.sku_code,
                    "warehouse": warehouse.pk,
                    "quantity": 2,
                }
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-cost-only-key",
    )

    assert created.status_code == 201
    assert created.data["data"]["calculated_cost"] == "8.0000"
    for field in price_fields:
        assert field not in created.data["data"]
        assert field not in created.data["data"]["items"][0]

    fulfillment = SampleFulfillment.objects.get(fulfillment_no="SAMPLE-COST-ONLY")
    created_item = fulfillment.items.get()
    assert created_item.unit_price is None
    assert created_item.currency == "CNY"
    assert created_item.sales_amount is None
    assert created_item.price_match_status == "not_imported"
    assert created_item.price_source == ""
    assert created_item.price_snapshot_at is None
    assert created_item.unit_cost == Decimal("4.0000")
    assert created_item.cost_amount == Decimal("8.0000")
    assert fulfillment.sales_amount is None
    assert fulfillment.calculated_cost == Decimal("8.0000")
    attribution = BdSampleAttributionSnapshot.objects.get(fulfillment=fulfillment)
    assert attribution.cost_amount == Decimal("8.0000")
    assert attribution.owner_id == user.pk
    assert attribution.currency == "CNY"
    assert attribution.pricing_status == "pending"
    historical_priced_at = timezone.now()
    QuerySet.update(
        SampleFulfillment.objects.filter(pk=fulfillment.pk),
        sales_amount=Decimal("123.0000"),
        pricing_status="full",
        priced_at=historical_priced_at,
    )
    fulfillment.refresh_from_db()
    assert fulfillment.sales_amount == Decimal("123.0000")
    assert fulfillment.pricing_status == "full"
    assert fulfillment.priced_at == historical_priced_at

    edited = client.patch(
        f"/api/internal/influencers/sample-fulfillments/{fulfillment.pk}/",
        {
            "items": [
                {
                    "site_code": "PH",
                    "external_product_id": "SAMPLE-COST-PRODUCT",
                    "requested_sku": second_sku.sku_code,
                    "warehouse": warehouse.pk,
                    "quantity": 3,
                }
            ]
        },
        format="json",
        HTTP_IF_MATCH='"1"',
    )

    assert edited.status_code == 200
    assert edited.data["data"]["calculated_cost"] == "9.0000"
    for field in price_fields:
        assert field not in edited.data["data"]
        assert field not in edited.data["data"]["items"][0]

    fulfillment.refresh_from_db()
    edited_item = fulfillment.items.get()
    assert edited_item.unit_price is None
    assert edited_item.currency == "CNY"
    assert edited_item.sales_amount is None
    assert edited_item.price_match_status == "not_imported"
    assert edited_item.price_source == ""
    assert edited_item.price_snapshot_at is None
    assert edited_item.unit_cost == Decimal("3.0000")
    assert edited_item.cost_amount == Decimal("9.0000")
    assert fulfillment.sales_amount is None
    assert fulfillment.pricing_status == "pending"
    assert fulfillment.priced_at is None
    assert fulfillment.calculated_cost == Decimal("9.0000")
    attribution.refresh_from_db()
    assert attribution.cost_amount == Decimal("9.0000")
    assert attribution.owner_id == user.pk
    assert attribution.currency == "CNY"
    assert attribution.pricing_status == "pending"
    today = timezone.localdate()
    performance = build_bd_performance(
        tenant=tenant,
        start_date=today,
        end_date=today,
        currency="CNY",
    )
    assert performance["totals"]["sample_cost"] == "9.0000"
    assert performance["totals"]["known_total_cost"] == "9.0000"
    assert performance["totals"]["investment"] is None


def test_requested_sku_empty_values_are_stored_as_null_and_non_empty_values_remain_unique():
    tenant = Tenant.objects.create(name="Tenant", code="requested-sku-null")
    user, client = user_with_permissions(tenant, "requested-sku-user", "influencers.fulfillment.manage")
    store, influencer, task = base_records(tenant, user, "requested-sku")

    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-NULL-SKU",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [
                {"site_code": "PH", "requested_sku": "", "quantity": 1},
                {"site_code": "PH", "requested_sku": "   ", "quantity": 1},
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="requested-sku-null-key",
    )
    assert response.status_code == 201
    fulfillment = SampleFulfillment.objects.get(fulfillment_no="SAMPLE-NULL-SKU")
    assert list(SampleItem.objects.filter(fulfillment=fulfillment).values_list("requested_sku", flat=True)) == [None, None]
    assert response.data["data"]["items"][0]["requested_sku"] is None

    duplicate = SampleItem(
        tenant=tenant,
        fulfillment=fulfillment,
        site_code="PH",
        requested_sku="NONEMPTY-SKU",
        quantity=1,
    )
    duplicate.save()
    with pytest.raises(IntegrityError), transaction.atomic():
        SampleItem(
            tenant=tenant,
            fulfillment=fulfillment,
            site_code="PH",
            requested_sku="NONEMPTY-SKU",
            quantity=1,
        ).save_base(force_insert=True)


def test_price_lookup_requires_tenant_store_site_and_returns_real_nulls():
    tenant = Tenant.objects.create(name="Tenant", code="price-lookup")
    other = Tenant.objects.create(name="Other", code="price-other")
    _, client = user_with_permissions(tenant, "catalog-viewer", "influencers.catalog.view")
    store = store_for(tenant, "price-store")
    other_store = store_for(other, "other-store")
    listing = StoreProductListing.objects.create(
        tenant=tenant,
        store=store,
        external_product_id="ITEM-1",
        parent_sku="PARENT",
        product_name="Product",
        site_code="PH",
        source="db-daren",
    )
    other_listing = StoreProductListing.objects.create(
        tenant=other,
        store=other_store,
        external_product_id="ITEM-1",
        product_name="Hidden",
        site_code="PH",
        source="db-daren",
    )
    SkuPriceSnapshot.objects.create(
        tenant=tenant,
        listing=listing,
        external_sku="SKU-1",
        original_price="10.0000",
        promotion_price=None,
        effective_price="10.0000",
        inbound_cost=None,
        currency="PHP",
        source="db-daren",
    )
    SkuPriceSnapshot.objects.create(
        tenant=other,
        listing=other_listing,
        external_sku="SKU-1",
        original_price="99.0000",
        effective_price="99.0000",
        currency="PHP",
        source="db-daren",
    )

    matched = client.get(
        "/api/internal/influencers/product-price-lookup/",
        {"store_id": store.pk, "site_code": "PH", "sku": "SKU-1"},
    )
    missing = client.get(
        "/api/internal/influencers/product-price-lookup/",
        {"store_id": store.pk, "site_code": "PH", "sku": "NOT-IMPORTED"},
    )

    assert matched.status_code == 200
    assert matched.data["data"]["matched"] is True
    assert len(matched.data["data"]["results"]) == 1
    assert matched.data["data"]["results"][0]["promotion_price"] is None
    for field in ("inbound_cost", "stock", "cost_updated_at"):
        assert field not in matched.data["data"]["results"][0]
    assert missing.data["data"] == {"matched": False, "reason": "data_source_not_imported", "results": []}


def test_illegal_status_transition_and_stale_version_are_rejected():
    tenant = Tenant.objects.create(name="Tenant", code="status-machine")
    user, client = user_with_permissions(
        tenant,
        "status-manager",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "status")

    illegal = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/status/",
        {"status": "completed"},
        format="json",
        HTTP_IF_MATCH="1",
    )
    started = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/status/",
        {"status": "in_progress"},
        format="json",
        HTTP_IF_MATCH="1",
    )
    stale = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/status/",
        {"status": "cancelled"},
        format="json",
        HTTP_IF_MATCH="1",
    )

    assert illegal.status_code == 400
    assert started.status_code == 200
    assert stale.status_code == 409


def test_outreach_task_create_and_update_support_parallel_bd_owners():
    tenant = Tenant.objects.create(name="Multi Owner Tenant", code="multi-owner-tenant")
    other_tenant = Tenant.objects.create(name="Other Multi Owner", code="other-multi-owner")
    user, client = user_with_permissions(
        tenant,
        "multi-owner-manager",
        "influencers.outreach.view",
        "influencers.outreach.manage",
    )
    make_bd_owner(tenant, user)
    second_owner = CustomUser.objects.create_user(
        username="multi-owner-second",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
        full_name="Second BD",
    )
    make_bd_owner(tenant, second_owner)
    foreign_owner = CustomUser.objects.create_user(
        username="multi-owner-foreign",
        tenant=other_tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    make_bd_owner(other_tenant, foreign_owner)
    store = store_for(tenant, "multi-owner-store")

    created = client.post(
        "/api/internal/influencers/outreach-tasks/",
        {
            "task_name": "Parallel owner task",
            "store": store.pk,
            "target_count": 1,
            "owners": [second_owner.pk, user.pk],
        },
        format="json",
    )

    assert created.status_code == 201
    task = OutreachTask.objects.get(pk=created.data["data"]["id"])
    assert set(task.owners.values_list("id", flat=True)) == {user.pk, second_owner.pk}
    assert set(created.data["data"]["owners"]) == {user.pk, second_owner.pk}
    assert set(created.data["data"]["owner_names"]) == {user.username, second_owner.full_name}
    assert task.owner_id == second_owner.pk

    updated = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"owners": [second_owner.pk]},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    rejected = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"owners": [foreign_owner.pk]},
        format="json",
        HTTP_IF_MATCH='"2"',
    )

    assert updated.status_code == 200
    task.refresh_from_db()
    assert list(task.owners.values_list("id", flat=True)) == [second_owner.pk]
    assert task.owner_id == second_owner.pk
    assert rejected.status_code == 400

    legacy_updated = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"owner": user.pk},
        format="json",
        HTTP_IF_MATCH='"2"',
    )

    assert legacy_updated.status_code == 200
    task.refresh_from_db()
    assert list(task.owners.values_list("id", flat=True)) == [user.pk]
    assert task.owner_id == user.pk


def test_sample_accepts_any_assigned_outreach_task_owner():
    tenant = Tenant.objects.create(name="Assigned Owner Tenant", code="assigned-owner")
    user, client = user_with_permissions(
        tenant,
        "assigned-owner-manager",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    make_bd_owner(tenant, user)
    primary_owner = CustomUser.objects.create_user(
        username="assigned-owner-primary",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    make_bd_owner(tenant, primary_owner)
    store = store_for(tenant, "assigned-owner-store")
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_name": "Assigned owner sample task",
            "store": store,
            "owners": [primary_owner, user],
        },
    )
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="assigned-owner-creator",
        name="Assigned owner creator",
        platform="tiktok",
    )

    sample = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "ASSIGNED-OWNER-SAMPLE",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="assigned-owner-sample",
    )

    assert sample.status_code == 201, sample.data
    assert sample.data["data"]["owner"] == user.pk


def test_linked_sample_defaults_to_signed_in_assigned_owner():
    tenant = Tenant.objects.create(name="Signed In Owner Tenant", code="signed-in-owner")
    user, client = user_with_permissions(
        tenant,
        "signed-in-owner-manager",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    make_bd_owner(tenant, user)
    primary_owner = CustomUser.objects.create_user(
        username="signed-in-owner-primary",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    make_bd_owner(tenant, primary_owner)
    store = store_for(tenant, "signed-in-owner-store")
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_name": "Signed-in owner sample task",
            "store": store,
            "owners": [primary_owner, user],
        },
    )
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="signed-in-owner-creator",
        name="Signed-in owner creator",
        platform="tiktok",
    )

    sample = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SIGNED-IN-OWNER-SAMPLE",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="signed-in-owner-sample",
    )

    assert sample.status_code == 201, sample.data
    assert task.owner_id == primary_owner.pk
    assert sample.data["data"]["owner"] == user.pk


def test_outreach_owner_migration_backfills_primary_owner_idempotently():
    tenant = Tenant.objects.create(name="Migration Tenant", code="owner-migration")
    user = CustomUser.objects.create_user(
        username="owner-migration-primary",
        tenant=tenant,
        user_type=CustomUser.UserType.INTERNAL,
    )
    _, _, task = base_records(tenant, user, "owner-migration")
    task.owners.clear()
    migration = importlib.import_module(
        "apps.influencers.migrations.0019_outreachtask_owners"
    )

    migration.copy_primary_owner(django_apps, None)
    migration.copy_primary_owner(django_apps, None)

    assert list(task.owners.values_list("id", flat=True)) == [user.pk]


def test_outreach_cycle_detail_uses_persisted_evidence_without_returning_identities(monkeypatch):
    from apps.influencers.outreach_cycle_metrics import ApplicationEvidence, SampleCapture
    from apps.influencers.outreach_cycle_sent import record_sent_evidence
    from apps.influencers.outreach_cycle_storage import _local_date, _scope, _start, store_capture

    tenant = Tenant.objects.create(name="Cycle tenant", code="cycle-tenant")
    user, client = user_with_permissions(tenant, "cycle-manager", "influencers.outreach.view", "influencers.outreach.manage")
    make_bd_owner(tenant, user)
    task = create_outreach_task(user=user, validated_data={
        "task_no": "CYCLE-1", "store": store_for(tenant, "cycle-store"), "owner": user,
        "external_product_id": "cycle-product",
    })
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    scope = _scope(task)
    old = ApplicationEvidence("already-there", "creator-old", True)
    baseline = SampleCapture(scope, _local_date(now), True, (old,))
    store_capture(baseline, captured_at=now, cycle_started_at=None)
    now += timedelta(seconds=1)
    task = transition_outreach_task(user=user, task=task, status="in_progress", expected_version=task.version)
    now += timedelta(days=7)
    observation = SampleCapture(scope, _local_date(now), True, (old, ApplicationEvidence("new", "creator-new", True)))
    start = _start(task)
    store_capture(observation, captured_at=now, cycle_started_at=start)
    document = {
        "version": 1, "tenant_id": scope.tenant_id, "task_id": scope.task_id,
        "store_id": scope.store_id, "product_id": scope.product_id,
        "starts_at": start.isoformat(), "ends_at": now.isoformat(),
        "channels": ["target_invitation", "affiliate_im"], "complete": True,
        "events": [
            {"event_id": "invite", "creator_open_id": "creator-new", "sent_at": start.isoformat(),
             "channel": "target_invitation", "outcome": "sent"},
            {"event_id": "im", "creator_open_id": "creator-new", "sent_at": start.isoformat(),
             "channel": "affiliate_im", "outcome": "sent"},
            {"event_id": "invite-other", "creator_open_id": "creator-x", "sent_at": start.isoformat(),
             "channel": "target_invitation", "outcome": "sent"},
            {"event_id": "fail", "creator_open_id": "creator-y", "sent_at": start.isoformat(),
             "channel": "affiliate_im", "outcome": "failed"},
        ],
    }
    assert record_sent_evidence(task=task, actor=user, document=document)[1] is False
    assert record_sent_evidence(task=task, actor=user, document=document, commit=True)[1] is True
    assert record_sent_evidence(task=task, actor=user, document=document, commit=True)[1] is False
    with pytest.raises(ValueError, match="no evidence was overwritten"):
        record_sent_evidence(task=task, actor=user, document={**document, "events": []}, commit=True)
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: _local_date(now))
    response = client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/")
    assert response.status_code == 200, response.data
    metrics = response.data["data"]["outreach_cycle"]
    assert (metrics["invited"], metrics["applications"], metrics["approved"]) == (2, 1, 1)
    assert metrics["creator_response_rate"] == "50.00%"
    assert metrics["sent_source_channels"] == ["affiliate_im", "target_invitation"]
    assert "creator-new" not in str(metrics)
    other = Tenant.objects.create(name="Other cycle tenant", code="other-cycle-tenant")
    _, outsider = user_with_permissions(other, "cycle-outsider", "influencers.outreach.view")
    assert outsider.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/").status_code == 404


def test_outreach_task_detail_patch_is_allowlisted_versioned_and_soft_deleted():
    tenant = Tenant.objects.create(name="Task Edit Tenant", code="task-edit-tenant")
    other_tenant = Tenant.objects.create(name="Other Task Edit Tenant", code="other-task-edit-tenant")
    user, client = user_with_permissions(
        tenant,
        "task-edit-manager",
        "influencers.outreach.view",
        "influencers.outreach.manage",
    )
    store, _, task = base_records(tenant, user, "task-edit")
    task.notes = "Existing fulfillment feedback"
    task.save(update_fields=["notes"])
    replacement_store = store_for(tenant, "replacement-store")
    foreign_store = store_for(other_tenant, "foreign-store")
    original_times = {
        "dispatch_time": task.dispatch_time,
        "outreach_at": task.outreach_at,
        "started_at": task.started_at,
        "finalized_at": task.finalized_at,
    }

    updated = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {
            "task_name": "Edited task",
            "dispatch_requirements": "  Show the product in use  ",
            "priority": "high",
            "store": replacement_store.id,
            "external_product_id": "EDITED-PRODUCT",
            "sku_prefix": "EDITED-SKU",
            "target_count": 2,
            "owner": user.id,
        },
        format="json",
        HTTP_IF_MATCH='"1"',
    )

    assert updated.status_code == 200
    assert updated.json()["data"]["dispatch_requirements"] == "Show the product in use"
    task.refresh_from_db()
    assert task.task_name == "Edited task"
    assert task.dispatch_requirements == "Show the product in use"
    assert task.notes == "Existing fulfillment feedback"
    assert task.priority == "high"
    assert task.store_id == replacement_store.id
    assert task.external_product_id == "EDITED-PRODUCT"
    assert task.sku_prefix == "EDITED-SKU"
    assert task.target_count == 2
    assert task.owner_id == user.id
    assert task.version == 2
    for field, value in original_times.items():
        assert getattr(task, field) == value

    stale = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"task_name": "Stale edit"},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    assert stale.status_code == 409
    task.refresh_from_db()
    assert task.task_name == "Edited task"

    state_override = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"status": "completed", "started_at": "2026-08-11T00:00:00Z"},
        format="json",
        HTTP_IF_MATCH='"2"',
    )
    assert state_override.status_code == 400

    foreign_relation = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"store": foreign_store.id},
        format="json",
        HTTP_IF_MATCH='"2"',
    )
    assert foreign_relation.status_code == 400

    _, view_only_client = user_with_permissions(
        tenant,
        "task-edit-viewer",
        "influencers.outreach.view",
    )
    forbidden = view_only_client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {"task_name": "Forbidden edit"},
        format="json",
        HTTP_IF_MATCH='"2"',
    )
    assert forbidden.status_code == 403

    foreign_user = CustomUser.objects.create_user(username="foreign-delete-user", tenant=other_tenant)
    _, _, foreign_task = base_records(other_tenant, foreign_user, "foreign-delete")
    foreign_delete = client.delete(
        f"/api/internal/influencers/outreach-tasks/{foreign_task.pk}/",
        HTTP_IF_MATCH='"1"',
    )
    assert foreign_delete.status_code == 404

    missing_version = client.delete(f"/api/internal/influencers/outreach-tasks/{task.pk}/")
    assert missing_version.status_code == 400
    task.refresh_from_db()
    assert task.is_deleted is False
    assert task.version == 2

    stale_delete = client.delete(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        HTTP_IF_MATCH='"1"',
    )
    assert stale_delete.status_code == 409

    deleted = client.delete(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        HTTP_IF_MATCH='"2"',
    )
    assert deleted.status_code == 200
    task.refresh_from_db()
    assert task.is_deleted is True
    assert task.version == 3
    assert client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/").status_code == 404


@pytest.mark.parametrize("terminal_status", [OutreachTask.Status.COMPLETED, OutreachTask.Status.CANCELLED])
def test_terminal_outreach_tasks_reject_business_and_attribution_updates(terminal_status):
    tenant = Tenant.objects.create(name="Terminal Edit Tenant", code=f"terminal-edit-{terminal_status}")
    user, client = user_with_permissions(
        tenant,
        f"terminal-edit-{terminal_status}",
        "influencers.outreach.manage",
    )
    store, influencer, task = base_records(tenant, user, f"terminal-edit-{terminal_status}")
    if terminal_status == OutreachTask.Status.COMPLETED:
        task.target_count = 1
        task.save()
        target = OutreachTarget.objects.get(task=task, influencer=influencer)
        completed = client.patch(
            f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/{target.pk}/",
            {"outreach_result": OutreachTarget.OutreachResult.SUCCESS},
            format="json",
            HTTP_IF_MATCH='"1"',
        )
        assert completed.status_code == 200
    else:
        cancelled = client.post(
            f"/api/internal/influencers/outreach-tasks/{task.pk}/status/",
            {"status": terminal_status},
            format="json",
            HTTP_IF_MATCH='"1"',
        )
        assert cancelled.status_code == 200

    task.refresh_from_db()
    before = {
        "task_name": task.task_name,
        "priority": task.priority,
        "store_id": task.store_id,
        "owner_id": task.owner_id,
        "target_count": task.target_count,
        "external_product_id": task.external_product_id,
    }
    update = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/",
        {
            "task_name": "terminal-edit-must-fail",
            "priority": "urgent",
            "store": store.pk,
            "owner": user.pk,
            "target_count": task.target_count + 1,
            "external_product_id": "TERMINAL-EDIT-MUST-FAIL",
        },
        format="json",
        HTTP_IF_MATCH=f'"{task.version}"',
    )

    assert update.status_code == 409
    task.refresh_from_db()
    assert {
        "task_name": task.task_name,
        "priority": task.priority,
        "store_id": task.store_id,
        "owner_id": task.owner_id,
        "target_count": task.target_count,
        "external_product_id": task.external_product_id,
    } == before


def test_bulk_tenant_owned_writes_are_disabled():
    tenant = Tenant.objects.create(name="Tenant", code="bulk-guard")
    user, _ = user_with_permissions(tenant, "bulk-user", "influencers.outreach.manage")
    store, influencer, task = base_records(tenant, user, "bulk")

    with pytest.raises(DjangoValidationError):
        OutreachTask.objects.filter(pk=task.pk).update(status=OutreachTask.Status.COMPLETED)
    with pytest.raises(DjangoValidationError):
        OutreachTask.objects.bulk_create([
            OutreachTask(
                tenant=tenant,
                task_no="BULK-2",
                influencer=influencer,
                store=store,
                dispatcher=user,
                owner=user,
            )
        ])
    with pytest.raises(DjangoValidationError):
        Influencer.objects.filter(pk=influencer.pk).update(status=Influencer.Status.INACTIVE)


def test_0025_grants_new_permissions_to_manager_and_administrator_roles():
    tenant = Tenant.objects.create(name="Tenant", code="permission-upgrade")
    manager = Role.objects.create(tenant=tenant, code="002", name="Influencer manager")
    administrator = Role.objects.create(tenant=tenant, code="administrator", name="Administrator")
    migration = importlib.import_module("apps.permissions.migrations.0025_expand_influencer_permissions")

    migration.seed(django_apps, None)

    expected = {code for code, *_ in migration.PERMISSIONS}
    assert expected <= set(manager.permissions.values_list("code", flat=True))
    assert expected <= set(administrator.permissions.values_list("code", flat=True))


def test_influencer_sensitive_fields_are_not_returned_or_searchable_and_status_is_versioned():
    tenant = Tenant.objects.create(name="Tenant", code="sensitive-profile")
    _, client = user_with_permissions(
        tenant,
        "profile-manager",
        "influencers.view",
        "influencers.manage",
    )
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="safe-code",
        name="Safe display name",
        platform="tiktok",
        handle="secret-handle",
        contact_name="Private Name",
        contact_phone="13800138000",
        contact_email="private@example.test",
        notes="private note",
    )

    listed = client.get("/api/internal/influencers/")
    searched = client.get("/api/internal/influencers/", {"search": "secret-handle"})
    item = listed.data["data"]["results"][0]
    for field in ("handle", "contact_name", "contact_phone", "contact_email", "notes"):
        assert field not in item
    assert searched.data["data"]["count"] == 0

    version = influencer.updated_at.isoformat()
    first = client.post(
        f"/api/internal/influencers/{influencer.pk}/status/",
        {"status": "inactive"},
        format="json",
        HTTP_IF_MATCH=version,
    )
    stale = client.post(
        f"/api/internal/influencers/{influencer.pk}/status/",
        {"status": "active"},
        format="json",
        HTTP_IF_MATCH=version,
    )
    assert first.status_code == 200
    assert stale.status_code == 409


def test_outreach_task_supports_multiple_targets_linked_count_and_soft_delete():
    tenant = Tenant.objects.create(name="Tenant", code="a2-multiple-targets")
    user, client = user_with_permissions(
        tenant,
        "a2-target-manager",
        "influencers.outreach.view",
        "influencers.outreach.manage",
    )
    store, influencer, task = base_records(tenant, user, "a2-targets")
    second = Influencer.objects.create(
        tenant=tenant,
        code="creator-a2-second",
        name="Creator second",
        platform="tiktok",
    )
    task.target_count = 2
    task.save()

    linked = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/",
        {"influencer": second.pk},
        format="json",
    )
    listed = client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/")

    assert linked.status_code == 201
    assert listed.status_code == 200
    assert listed.data["data"]["count"] == 2
    assert client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/").data["data"]["linked_count"] == 2

    first_target = OutreachTarget.objects.get(task=task, influencer=influencer)
    deleted = client.delete(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/{first_target.pk}/",
        HTTP_IF_MATCH='"1"',
    )
    hidden = client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/")
    restored = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/",
        {"influencer": influencer.pk},
        format="json",
        HTTP_IF_MATCH='"2"',
    )

    assert deleted.status_code == 200
    assert hidden.data["data"]["count"] == 1
    assert restored.status_code == 200
    assert OutreachTarget.objects.filter(pk=first_target.pk, is_deleted=False).exists()


def test_single_target_terminal_result_auto_completes_task_once():
    tenant = Tenant.objects.create(name="Tenant", code="a2-auto-complete")
    user, client = user_with_permissions(
        tenant,
        "a2-auto-complete-user",
        "influencers.outreach.view",
        "influencers.outreach.manage",
    )
    _, influencer, task = base_records(tenant, user, "a2-auto")
    task.target_count = 1
    task.save()
    target = OutreachTarget.objects.get(task=task, influencer=influencer)

    first = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/{target.pk}/",
        {"outreach_result": "success"},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    task.refresh_from_db()
    finalized_at = task.finalized_at
    second = client.patch(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/{target.pk}/",
        {"notes": "terminal target"},
        format="json",
        HTTP_IF_MATCH='"2"',
    )
    task.refresh_from_db()

    assert first.status_code == 200
    assert second.status_code == 409
    assert task.status == OutreachTask.Status.COMPLETED
    assert task.finalized_at == finalized_at


def test_blacklisted_influencer_cannot_be_added_to_outreach_task():
    tenant = Tenant.objects.create(name="Tenant", code="target-blacklist")
    user, client = user_with_permissions(
        tenant,
        "target-blacklist-manager",
        "influencers.outreach.manage",
    )
    _, _, task = base_records(tenant, user, "target-blacklist")
    blocked = Influencer.objects.create(
        tenant=tenant,
        code="blocked-target",
        name="Blocked target",
        platform="tiktok",
    )
    InfluencerRestriction.objects.create(
        tenant=tenant,
        influencer=blocked,
        is_blacklisted=True,
        reason="risk",
        created_by=user,
    )

    response = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/",
        {"influencer": blocked.pk},
        format="json",
    )

    assert response.status_code == 409
    assert not OutreachTarget.objects.filter(task=task, influencer=blocked).exists()


def test_inactive_influencer_cannot_be_added_or_receive_a_sample():
    tenant = Tenant.objects.create(name="Inactive Influencer Tenant", code="inactive-influencer")
    user, client = user_with_permissions(
        tenant,
        "inactive-influencer-manager",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "inactive-influencer")
    inactive = Influencer.objects.create(
        tenant=tenant,
        code="inactive-target",
        name="Inactive target",
        platform="tiktok",
        status=Influencer.Status.INACTIVE,
    )

    create_task = client.post(
        "/api/internal/influencers/outreach-tasks/",
        {
            "task_no": "INACTIVE-CREATE-TASK",
            "task_name": "Reject inactive creator during task creation",
            "influencer": inactive.pk,
            "store": store.pk,
            "owner": user.pk,
            "target_count": 1,
        },
        format="json",
    )
    assert create_task.status_code == 409
    assert not OutreachTask.objects.filter(task_no="INACTIVE-CREATE-TASK").exists()

    add_target = client.post(
        f"/api/internal/influencers/outreach-tasks/{task.pk}/targets/",
        {"influencer": inactive.pk},
        format="json",
    )
    assert add_target.status_code == 409
    assert not OutreachTarget.objects.filter(task=task, influencer=inactive).exists()

    target = OutreachTarget.objects.get(task=task, influencer=influencer)
    influencer.status = Influencer.Status.INACTIVE
    influencer.save(update_fields=["status", "updated_at"])
    sample = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "INACTIVE-SAMPLE",
            "outreach_task": task.pk,
            "outreach_target": target.pk,
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="inactive-sample-key",
    )

    assert sample.status_code == 409
    assert not SampleFulfillment.objects.filter(fulfillment_no="INACTIVE-SAMPLE").exists()


def test_sample_order_number_marks_new_fulfillment_as_shipped():
    tenant = Tenant.objects.create(name="Tenant", code="sample-order-shipped")
    user, client = user_with_permissions(
        tenant,
        "sample-order-manager",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-order")
    target = OutreachTarget.objects.get(task=task, influencer=influencer)

    response = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-SHIPPED",
            "outreach_task": task.pk,
            "outreach_target": target.pk,
            "sample_order_no": "ORDER-001",
            "items": [],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-shipped-on-create",
    )

    assert response.status_code == 201
    fulfillment = SampleFulfillment.objects.get(fulfillment_no="SAMPLE-SHIPPED")
    assert fulfillment.store_id == store.pk
    assert fulfillment.status == SampleFulfillment.Status.SHIPPED
    assert fulfillment.shipped_at is not None


def _new_affiliate_order(
    tenant,
    *,
    data_time,
    product_id="P-1",
    fully_returned="否",
    order_status="completed",
    settlement_status="已结算",
    order_id=None,
):
    order_id = order_id or f"ORDER-{data_time.timestamp()}"
    order = AffiliateOrderSnapshot(
        tenant=tenant,
        source="affiliate_orders_report",
        source_row_key=affiliate_order_source_row_key(
            data_time=data_time,
            shop_abbr="store-affiliate",
            site="PH",
            order_id=order_id,
            sku_id="SKU-1",
        ),
        row_hash="a" * 64,
        data_time=data_time,
        shop_abbr="store-affiliate",
        site="PH",
        order_id=order_id,
        product_id=product_id,
        sku_id="SKU-1",
        payment_amount=Decimal("1000"),
        estimated_commission_base=Decimal("1000"),
        currency="PHP",
        quantity=2,
        fully_returned=fully_returned,
        settlement_status=settlement_status,
        order_status=order_status,
        creator_username="creator-account",
        creator_username_normalized="creator-account",
        actual_paid_commission=Decimal("0"),
        estimated_paid_commission=Decimal("10"),
    )
    order.save()
    return order


def test_affiliate_order_constraints_are_tenant_scoped_and_csv_replay_is_idempotent(tmp_path, monkeypatch):
    tenant = Tenant.objects.create(name="Affiliate tenant", code="affiliate-constraints")
    other_tenant = Tenant.objects.create(name="Other affiliate tenant", code="affiliate-other")
    when = timezone.now() - timedelta(days=2)
    order = _new_affiliate_order(tenant, data_time=when)
    duplicate = AffiliateOrderSnapshot.objects.get(pk=order.pk)
    duplicate.pk = None
    duplicate._state.adding = True
    with pytest.raises((IntegrityError, DjangoValidationError)):
        duplicate.save(force_insert=True)
    foreign = _new_affiliate_order(other_tenant, data_time=when)
    assert AffiliateOrderSnapshot.objects.filter(tenant=tenant, pk=foreign.pk).exists() is False

    csv_path = tmp_path / "affiliate.csv"
    header = "data_time,shop_abbr,site,order_id,product_id,sku_id,creator_username,payment_amount,quantity,currency,fully_returned,order_status,actual_paid_commission,estimated_paid_commission,export_time\n"
    row = "2026-08-16,store-affiliate,PH,CSV-1,P-1,SKU-1,creator-account,100,1,PHP,否,completed,0,10,2026-08-17T10:00:00+00:00\n"
    csv_path.write_text(header + row, encoding="utf-8")
    first_output, second_output = StringIO(), StringIO()
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=first_output,
    )
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=second_output,
    )
    assert "created=1" in first_output.getvalue()
    assert "noop=1" in second_output.getvalue()
    assert "CSV-1" not in first_output.getvalue()
    assert AffiliateOrderRevision.objects.filter(tenant=tenant).count() == 0

    csv_path.write_text(
        header + row.replace(",100,", ",120,").replace("10:00:00", "11:00:00"),
        encoding="utf-8",
    )
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=StringIO(),
    )
    assert AffiliateOrderRevision.objects.filter(tenant=tenant).count() == 1

    imported = AffiliateOrderSnapshot.objects.get(tenant=tenant, order_id="CSV-1")
    original_full_clean = AffiliateOrderSnapshot.full_clean

    def reject_import_update(instance, *args, **kwargs):
        if instance.pk == imported.pk:
            raise DjangoValidationError("forced validation failure")
        return original_full_clean(instance, *args, **kwargs)

    monkeypatch.setattr(AffiliateOrderSnapshot, "full_clean", reject_import_update)
    csv_path.write_text(
        header + row.replace(",100,", ",140,").replace("10:00:00", "12:00:00"),
        encoding="utf-8",
    )
    with pytest.raises(CommandError, match="Affiliate import failed"):
        call_command(
            "import_affiliate_orders_csv",
            tenant_id=tenant.pk,
            file=str(csv_path),
            source="affiliate_orders_report",
            stdout=StringIO(),
        )
    imported.refresh_from_db()
    assert imported.payment_amount == Decimal("120")
    assert AffiliateOrderRevision.objects.filter(tenant=tenant).count() == 1


def test_affiliate_csv_rejects_stale_rows_and_counts_same_timestamp_conflicts(tmp_path):
    tenant = Tenant.objects.create(name="Affiliate freshness tenant", code="affiliate-freshness")
    csv_path = tmp_path / "affiliate-freshness.csv"
    header = "data_time,shop_abbr,site,order_id,product_id,sku_id,creator_username,payment_amount,quantity,currency,fully_returned,order_status,actual_paid_commission,estimated_paid_commission,export_time\n"
    initial = "2026-08-16,store-affiliate,PH,CSV-FRESH-1,P-1,SKU-1,creator-account,100,1,PHP,否,completed,0,10,2026-08-17T10:00:00+00:00\n"
    csv_path.write_text(header + initial, encoding="utf-8")
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=StringIO(),
    )

    stale = initial.replace(",100,", ",120,").replace("10:00:00", "09:00:00")
    stale_output = StringIO()
    csv_path.write_text(header + stale, encoding="utf-8")
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=stale_output,
    )
    assert "updated=0" in stale_output.getvalue()
    assert "conflict=0" in stale_output.getvalue()
    assert "rejected=1" in stale_output.getvalue()
    assert AffiliateOrderSnapshot.objects.get(tenant=tenant).payment_amount == Decimal("100")

    conflict = initial.replace(",100,", ",130,")
    conflict_output = StringIO()
    csv_path.write_text(header + conflict, encoding="utf-8")
    call_command(
        "import_affiliate_orders_csv",
        tenant_id=tenant.pk,
        file=str(csv_path),
        source="affiliate_orders_report",
        stdout=conflict_output,
    )
    assert "conflict=1" in conflict_output.getvalue()
    assert "rejected=1" in conflict_output.getvalue()
    assert AffiliateOrderRevision.objects.filter(tenant=tenant).count() == 0


def test_affiliate_decimal_limits_and_currency_allowlist_are_exact():
    assert parse_decimal("1234567890123456.1234", field="amount") == Decimal("1234567890123456.1234")
    with pytest.raises(ValueError, match="too_many_digits"):
        parse_decimal("12345678901234567.1234", field="amount")
    with pytest.raises(ValueError, match="too_many_decimal_places"):
        parse_decimal("1.12345", field="amount")

    tenant = Tenant.objects.create(name="Currency validation tenant", code="currency-validation")
    order = _new_affiliate_order(tenant, data_time=timezone.now() - timedelta(days=1))
    order.currency = "EUR"
    with pytest.raises(DjangoValidationError):
        order.full_clean()


def test_bd_attribution_requires_product_in_strict_mode_and_uses_latest_sample_in_fallback():
    tenant = Tenant.objects.create(name="Attribution tenant", code="attribution-rules")
    user, _ = user_with_permissions(tenant, "attribution-owner")
    make_bd_owner(tenant, user)
    store = store_for(tenant, "store-affiliate")
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="creator-account",
        name="Creator",
        platform="tiktok",
        handle="creator-account",
    )
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_no": "ATTRIBUTION-TASK",
            "influencer": influencer,
            "store": store,
            "owner": user,
            "external_product_id": "P-1",
        },
    )
    target, _ = add_outreach_target(user=user, task=task, influencer=influencer)
    old_fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="attribution-old",
        validated_data={"fulfillment_no": "ATTRIBUTION-OLD", "outreach_task": task, "outreach_target": target},
        item_payloads=[],
    )
    new_fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="attribution-new",
        validated_data={"fulfillment_no": "ATTRIBUTION-NEW", "outreach_task": task, "outreach_target": target},
        item_payloads=[],
    )
    old_sample = BdSampleAttributionSnapshot.objects.get(fulfillment=old_fulfillment)
    new_sample = BdSampleAttributionSnapshot.objects.get(fulfillment=new_fulfillment)
    old_sample.sampled_at = timezone.now() - timedelta(days=4)
    old_sample.product_id = "P-1"
    old_sample.save()
    new_sample.sampled_at = timezone.now() - timedelta(days=2)
    new_sample.product_id = "P-1"
    new_sample.save()

    other_product = _new_affiliate_order(
        tenant,
        data_time=timezone.now() - timedelta(days=1),
        product_id="P-2",
    )
    bounds = {"start_date": other_product.data_time.date(), "end_date": other_product.data_time.date()}
    assert refresh_order_attributions(tenant=tenant, attribution="strict", **bounds)["created"] == 0
    fallback = refresh_order_attributions(tenant=tenant, attribution="fallback", **bounds)
    assert fallback["created"] == 1
    attribution = BdOrderAttributionSnapshot.objects.get(order_snapshot=other_product, rule="fallback")
    assert attribution.sample_attribution_id == new_sample.pk

    refunded = _new_affiliate_order(
        tenant,
        data_time=timezone.now() - timedelta(days=1),
        product_id="P-1",
        fully_returned="是",
        order_id="ORDER-REFUNDED",
    )
    cancelled = _new_affiliate_order(
        tenant,
        data_time=timezone.now() - timedelta(days=1),
        product_id="P-1",
        order_status="cancelled",
        settlement_status="不符合条件",
        order_id="ORDER-CANCELLED",
    )
    refresh_order_attributions(tenant=tenant, attribution="strict", **bounds)
    assert not BdOrderAttributionSnapshot.objects.filter(order_snapshot__in=[refunded, cancelled]).exists()


def test_standalone_sample_is_attributed_to_its_owner_and_deduplicates_order_sku():
    tenant = Tenant.objects.create(name="Standalone attribution tenant", code="standalone-attribution")
    user = CustomUser.objects.create_user(username="standalone-owner", tenant=tenant)
    make_bd_owner(tenant, user)
    store = store_for(tenant, "store-affiliate")
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="creator-account",
        name="Creator",
        platform="tiktok",
        handle="creator-account",
    )
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="standalone-attribution",
        validated_data={
            "fulfillment_no": "STANDALONE-1",
            "link_type": "YYJL",
            "influencer": influencer,
            "store": store,
            "owner": user,
            "external_product_id": "P-1",
            "product_name_snapshot": "Product",
        },
        item_payloads=[],
    )
    # Keep the sample (one hour earlier) inside the same reporting day in UTC.
    order_time = (timezone.now() - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    sample = BdSampleAttributionSnapshot.objects.get(fulfillment=fulfillment)
    sample.sampled_at = order_time - timedelta(hours=1)
    sample.shop_abbr = "store-affiliate"
    # Imported snapshots may retain a Feishu option id instead of PH/MY/TH.
    # Country reporting must fall back to the authoritative store country.
    sample.site = "optV1klsyF"
    sample.product_id = "P-1"
    sample.save()
    order = _new_affiliate_order(tenant, data_time=order_time)
    duplicate = _new_affiliate_order(tenant, data_time=order_time + timedelta(minutes=1))
    duplicate.order_id = order.order_id
    duplicate.source_row_key = affiliate_order_source_row_key(
        data_time=duplicate.data_time,
        shop_abbr=duplicate.shop_abbr,
        site=duplicate.site,
        order_id=duplicate.order_id,
        sku_id=duplicate.sku_id,
    )
    duplicate.save()

    result = refresh_order_attributions(
        tenant=tenant, attribution="strict", start_date=order_time.date(), end_date=order_time.date(),
    )

    assert result["created"] == 1
    attribution = BdOrderAttributionSnapshot.objects.get(tenant=tenant)
    assert attribution.owner_id == user.pk
    assert attribution.order_id == order.order_id
    assert attribution.sku_id == order.sku_id

    corrected_owner = CustomUser.objects.create_user(
        username="corrected-standalone-owner",
        tenant=tenant,
    )
    make_bd_owner(tenant, corrected_owner)
    QuerySet.update(
        BdSampleAttributionSnapshot.objects.filter(pk=sample.pk),
        owner=corrected_owner,
    )
    corrected = build_bd_performance(
        tenant=tenant,
        start_date=order_time.date(),
        end_date=order_time.date(),
        attribution="strict",
        currency="CNY",
    )
    corrected_row = next(
        row for row in corrected["rows"] if row["owner_id"] == corrected_owner.pk
    )
    assert corrected_row["valid_order_count"] == 1
    attribution.refresh_from_db()
    assert attribution.owner_id == user.pk
    assert corrected["totals"]["gmv_php"] == "1000.0000"
    assert corrected["totals"]["gmv_myr"] == "0.0000"
    assert corrected["totals"]["gmv_thb"] == "0.0000"
    philippines = next(
        country for country in corrected_row["country_breakdown"]
        if country["country_code"] == "PH"
    )
    assert philippines == {
        "country_code": "PH",
        "country": "菲律宾",
        "currency": "PHP",
        "sample_count": 1,
        "shipped_count": 0,
        "valid_order_count": 1,
        "gmv": "1000.0000",
    }


def test_bd_performance_requires_both_permissions_and_empty_tenant_is_not_imported():
    tenant = Tenant.objects.create(name="Performance tenant", code="performance-empty")
    _, client = user_with_permissions(
        tenant,
        "performance-viewer",
        "influencers.outreach.view",
        "influencers.fulfillment.view",
    )
    response = client.get("/api/internal/influencers/bd-performance/", {"currency": "PHP"})
    assert response.status_code == 200
    assert response.data["data"]["source_status"] == "not_imported"
    assert response.data["data"]["totals"]["gmv"] is None
    assert response.data["data"]["totals"]["eligibility_complete"] is False
    assert response.data["data"]["rates"] == {}
    assert response.data["data"]["rate_details"] == []
    assert response.data["data"]["rate_missing"] is False
    assert response.data["data"]["missing_exchange_rates"] == []

    _, denied_client = user_with_permissions(
        tenant,
        "performance-outreach-only",
        "influencers.outreach.view",
    )
    assert denied_client.get("/api/internal/influencers/bd-performance/").status_code == 403


def test_bd_performance_allows_completed_range_after_latest_imported_order():
    tenant = Tenant.objects.create(name="Performance lag tenant", code="performance-lag")
    _, client = user_with_permissions(
        tenant,
        "performance-lag-viewer",
        "influencers.outreach.view",
        "influencers.fulfillment.view",
    )
    order_day = timezone.localdate() - timedelta(days=3)
    _new_affiliate_order(
        tenant,
        data_time=timezone.make_aware(datetime.combine(order_day, time.min)),
    )

    response = client.get(
        "/api/internal/influencers/bd-performance/",
        {
            "start_date": order_day.isoformat(),
            "end_date": (timezone.localdate() - timedelta(days=1)).isoformat(),
        },
    )

    assert response.status_code == 200
    assert response.data["data"]["data_as_of"] == order_day.isoformat()


@pytest.mark.parametrize("days_from_today", [0, 1])
def test_bd_performance_rejects_today_and_future_end_dates(days_from_today):
    tenant = Tenant.objects.create(
        name=f"Performance incomplete range tenant {days_from_today}",
        code=f"performance-incomplete-range-{days_from_today}",
    )
    _, client = user_with_permissions(
        tenant,
        f"performance-incomplete-range-viewer-{days_from_today}",
        "influencers.outreach.view",
        "influencers.fulfillment.view",
    )
    end_date = timezone.localdate() + timedelta(days=days_from_today)

    response = client.get(
        "/api/internal/influencers/bd-performance/",
        {
            "start_date": (end_date - timedelta(days=1)).isoformat(),
            "end_date": end_date.isoformat(),
        },
    )

    assert response.status_code == 400
    assert response.data["data"]["end_date"] == "end_date must not exceed yesterday."


def test_bd_performance_export_and_zero_gmv_diagnostic_are_authorized_and_safe():
    tenant = Tenant.objects.create(name="Performance export tenant", code="performance-export")
    _, client = user_with_permissions(
        tenant,
        "performance-export-viewer",
        "influencers.outreach.view",
        "influencers.fulfillment.view",
    )
    export = client.get("/api/internal/influencers/bd-performance/export/")
    assert export.status_code == 200
    assert export["Content-Type"].startswith("text/csv")
    assert export["X-Content-Type-Options"] == "nosniff"
    assert b"owner_id" in export.content
    diagnostic = client.get("/api/internal/influencers/bd-performance/diagnostics/")
    assert diagnostic.status_code == 200
    assert diagnostic.data["data"]["is_zero_gmv"] is False
    assert "orders_not_imported" in diagnostic.data["data"]["reason_codes"]


def test_sample_fulfillment_detail_edit_soft_delete_restore_and_sku_cost_refresh_contract():
    tenant = Tenant.objects.create(name="Sample lifecycle tenant", code="sample-lifecycle")
    user, client = user_with_permissions(
        tenant,
        "sample-lifecycle-user",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-lifecycle")
    warehouse = sample_warehouse(tenant, "lifecycle")
    task.target_count = 2
    task.save()

    created = client.post(
        "/api/internal/influencers/sample-fulfillments/",
        {
            "fulfillment_no": "SAMPLE-LIFECYCLE",
            "outreach_task": task.pk,
            "influencer": influencer.pk,
            "store": store.pk,
            "owner": user.pk,
            "quick_tags": ["重点", "重点"],
            "items": [{
                "site_code": "PH",
                "requested_sku": "SKU-A",
                "warehouse": warehouse.pk,
                "quantity": 1,
            }],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sample-lifecycle-key",
    )
    assert created.status_code == 201
    fulfillment_id = created.data["data"]["id"]
    assert created.data["data"]["link_type"] == "DRJL"
    assert created.data["data"]["quick_tags"] == ["重点"]
    assert created.data["data"]["video_deadline_at"] is not None

    detail = client.get(f"/api/internal/influencers/sample-fulfillments/{fulfillment_id}/")
    assert detail.status_code == 200
    assert detail.data["data"]["video_match_count"] == 0

    edited = client.patch(
        f"/api/internal/influencers/sample-fulfillments/{fulfillment_id}/",
        {
            "sample_order_no": "ORDER-1",
            "notes": "edited",
            "link_type": "TKOne",
            "quick_tags": ["已发货"],
            "items": [
                {"site_code": "PH", "requested_sku": "SKU-A", "warehouse": warehouse.pk, "quantity": 2},
                {"site_code": "PH", "requested_sku": "SKU-B", "warehouse": warehouse.pk, "quantity": 1},
            ],
        },
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    assert edited.status_code == 200
    assert edited.data["data"]["version"] == 2
    assert edited.data["data"]["link_type"] == "TKOne"
    assert edited.data["data"]["sku_quantity"] == 3

    deleted = client.delete(
        f"/api/internal/influencers/sample-fulfillments/{fulfillment_id}/",
        HTTP_IF_MATCH='"2"',
    )
    assert deleted.status_code == 200
    assert deleted.data["data"]["is_deleted"] is True
    assert client.get("/api/internal/influencers/sample-fulfillments/").data["data"]["count"] == 0
    deleted_list = client.get(
        "/api/internal/influencers/sample-fulfillments/",
        {"include_deleted": "true"},
    )
    assert deleted_list.data["data"]["count"] == 1

    restored = client.post(
        f"/api/internal/influencers/sample-fulfillments/{fulfillment_id}/restore/",
        HTTP_IF_MATCH='"3"',
    )
    assert restored.status_code == 200
    assert restored.data["data"]["is_deleted"] is False


def test_sample_timeout_video_recovery_and_task_completion_summary_are_idempotent():
    tenant = Tenant.objects.create(name="Sample automation tenant", code="sample-automation")
    user, client = user_with_permissions(
        tenant,
        "sample-automation-user",
        "influencers.outreach.view",
        "influencers.outreach.manage",
        "influencers.fulfillment.view",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-automation")
    task.target_count = 1
    task.save()
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="sample-automation-key",
        validated_data={
            "fulfillment_no": "SAMPLE-AUTOMATION",
            "outreach_task": task,
            "influencer": influencer,
            "store": store,
            "owner": user,
        },
        item_payloads=[],
    )
    old_deadline = timezone.now() - timedelta(days=1)
    QuerySet.update(
        SampleFulfillment.objects.filter(pk=fulfillment.pk),
        video_deadline_at=old_deadline,
    )
    first = mark_overdue_sample_fulfillments(actor=user, tenant=tenant, now=timezone.now())
    second = mark_overdue_sample_fulfillments(actor=user, tenant=tenant, now=timezone.now())
    fulfillment.refresh_from_db()
    assert first["marked"] == 1
    assert second["marked"] == 0
    assert fulfillment.status == SampleFulfillment.Status.OVERDUE
    assert fulfillment.status_events.filter(to_status=SampleFulfillment.Status.OVERDUE).count() == 1

    VideoResult.objects.create(
        tenant=tenant,
        influencer=influencer,
        outreach_task=task,
        sample_fulfillment=fulfillment,
        store=store,
        content_type=VideoResult.ContentType.VIDEO,
        platform="tiktok",
        external_content_id="video-sample-automation",
        metric_date=timezone.localdate(),
        published_at=timezone.now(),
        currency="PHP",
    )
    recovered = refresh_sample_fulfillment_video_status(user=user, fulfillment=fulfillment)
    assert recovered.status == SampleFulfillment.Status.PUBLISHED
    task.refresh_from_db()
    assert task.status == OutreachTask.Status.COMPLETED

    task_detail = client.get(f"/api/internal/influencers/outreach-tasks/{task.pk}/")
    assert task_detail.status_code == 200
    data = task_detail.data["data"]
    assert data["sample_fulfillment_count"] == 1
    assert data["sample_fulfillment_completed_count"] == 1
    assert data["sample_fulfillment_video_match_count"] == 1
    assert data["completion_validation"]["target_reached"] is True


def test_sample_timeout_rechecks_published_video_after_stale_candidate_scan(monkeypatch):
    tenant = Tenant.objects.create(name="Sample timeout race tenant", code="sample-timeout-race")
    user, _ = user_with_permissions(
        tenant,
        "sample-timeout-race-user",
        "influencers.outreach.manage",
        "influencers.fulfillment.manage",
    )
    store, influencer, task = base_records(tenant, user, "sample-timeout-race")
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="sample-timeout-race-key",
        validated_data={
            "fulfillment_no": "SAMPLE-TIMEOUT-RACE",
            "outreach_task": task,
            "influencer": influencer,
            "store": store,
            "owner": user,
        },
        item_payloads=[],
    )
    QuerySet.update(
        SampleFulfillment.objects.filter(pk=fulfillment.pk),
        video_deadline_at=timezone.now() - timedelta(days=1),
    )
    VideoResult.objects.create(
        tenant=tenant,
        influencer=influencer,
        outreach_task=task,
        sample_fulfillment=fulfillment,
        store=store,
        content_type=VideoResult.ContentType.VIDEO,
        platform="tiktok",
        external_content_id="video-timeout-race",
        metric_date=timezone.localdate(),
        published_at=timezone.now(),
        currency="PHP",
    )

    # Force the first scan to look stale; the lock-time check must still win.
    monkeypatch.setattr(
        "apps.influencers.services.Exists",
        lambda _query: Value(False, output_field=BooleanField()),
    )
    result = mark_overdue_sample_fulfillments(actor=user, tenant=tenant, now=timezone.now())

    fulfillment.refresh_from_db()
    assert result == {"marked": 0, "skipped_with_video": 1}
    assert fulfillment.status == SampleFulfillment.Status.PUBLISHED
    assert not fulfillment.status_events.filter(to_status=SampleFulfillment.Status.OVERDUE).exists()


def test_refresh_deletes_invalid_current_rule_version_and_keeps_source_scoped_lines():
    tenant = Tenant.objects.create(name="Refresh deletion tenant", code="refresh-deletion")
    user, _ = user_with_permissions(tenant, "refresh-owner")
    make_bd_owner(tenant, user)
    store = store_for(tenant, "store-affiliate")
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="refresh-creator",
        name="Refresh creator",
        platform="tiktok",
        handle="creator-account",
    )
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_no": "REFRESH-TASK",
            "influencer": influencer,
            "store": store,
            "owner": user,
            "external_product_id": "P-1",
        },
    )
    target, _ = add_outreach_target(user=user, task=task, influencer=influencer)
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="refresh-sample",
        validated_data={"fulfillment_no": "REFRESH-SAMPLE", "outreach_task": task, "outreach_target": target},
        item_payloads=[],
    )
    first_order = _new_affiliate_order(
        tenant,
        data_time=timezone.now() - timedelta(days=1),
    )
    first_order.source = "affiliate-a"
    first_order.order_id = "SHARED-ORDER"
    first_order.save()
    second_order = _new_affiliate_order(
        tenant,
        data_time=first_order.data_time + timedelta(minutes=1),
        order_status="COMPLETED",
    )
    second_order.source = "affiliate-b"
    second_order.order_id = "SHARED-ORDER"
    second_order.save()
    sample = BdSampleAttributionSnapshot.objects.get(fulfillment=fulfillment)
    sample.sampled_at = first_order.data_time - timedelta(hours=1)
    sample.product_id = "P-1"
    sample.save()

    bounds = {"start_date": first_order.data_time.date(), "end_date": second_order.data_time.date()}
    refreshed = refresh_order_attributions(tenant=tenant, attribution="strict", **bounds)
    assert refreshed["created"] == 1
    performance = build_bd_performance(
        tenant=tenant,
        start_date=first_order.data_time.date(),
        end_date=first_order.data_time.date(),
        attribution="strict",
        currency="PHP",
    )
    assert performance["totals"]["item_quantity"] == 2
    assert performance["totals"]["valid_orders"] == 1

    first_order.fully_returned = "是"
    first_order.save(update_fields=["fully_returned"])
    second_order.fully_returned = "是"
    second_order.save(update_fields=["fully_returned"])
    invalidated = refresh_order_attributions(tenant=tenant, attribution="strict", **bounds)
    assert invalidated["deleted"] == 1
    assert not BdOrderAttributionSnapshot.objects.filter(
        tenant=tenant,
        rule_version=rule_version_for("strict"),
    ).exists()


def test_bd_performance_shipped_count_reads_frozen_attribution_fields():
    tenant = Tenant.objects.create(name="Current shipment tenant", code="current-shipment")
    user, _ = user_with_permissions(tenant, "current-shipment-owner")
    make_bd_owner(tenant, user)
    store = store_for(tenant, "current-shipment-store")
    influencer = Influencer.objects.create(
        tenant=tenant,
        code="current-shipment-creator",
        name="Current shipment creator",
        platform="tiktok",
        handle="current-shipment-creator",
    )
    task = create_outreach_task(
        user=user,
        validated_data={
            "task_no": "CURRENT-SHIPMENT-TASK",
            "influencer": influencer,
            "store": store,
            "owner": user,
        },
    )
    target, _ = add_outreach_target(user=user, task=task, influencer=influencer)
    fulfillment, _ = create_sample_fulfillment(
        user=user,
        request_key="current-shipment-sample",
        validated_data={
            "fulfillment_no": "CURRENT-SHIPMENT-SAMPLE",
            "outreach_task": task,
            "outreach_target": target,
        },
        item_payloads=[],
    )
    sample = BdSampleAttributionSnapshot.objects.get(fulfillment=fulfillment)
    sample.sample_status = SampleFulfillment.Status.SHIPPED
    sample.shipped_at = timezone.now()
    sample.save()
    report_date = timezone.localtime(sample.sampled_at).date()
    before_current_update = build_bd_performance(
        tenant=tenant,
        start_date=report_date,
        end_date=report_date,
        currency="PHP",
    )
    assert before_current_update["totals"]["shipped_count"] == 1

    fulfillment.sample_order_no = "CURRENT-SAMPLE-ORDER"
    fulfillment.save(update_fields=["sample_order_no"])
    after_current_update = build_bd_performance(
        tenant=tenant,
        start_date=report_date,
        end_date=report_date,
        currency="PHP",
    )
    assert after_current_update["totals"]["shipped_count"] == 1


def test_batch_sample_cost_preserves_zero_null_and_warehouse_partition(django_assert_num_queries):
    from apps.influencers.sample_costs import confirmed_sample_cost_for, confirmed_sample_costs_for
    tenant = Tenant.objects.create(name='Batch cost boundaries', code='batch-cost-boundaries')
    user, _ = user_with_permissions(tenant, 'batch-cost-boundary-user', 'influencers.fulfillment.manage')
    warehouses = [sample_warehouse(tenant, 'boundary-a'), sample_warehouse(tenant, 'boundary-b')]
    spu = ProductSPU.objects.create(tenant=tenant, spu_code='BOUNDARY', product_name='Boundary')
    zero = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code='BOUNDARY-ZERO')
    unknown = ProductSKU.objects.create(tenant=tenant, spu=spu, sku_code='BOUNDARY-NULL')
    now = timezone.now()
    for sku, warehouse, number, amount in [
        (zero, warehouses[0], 1, Decimal('0')),
        (zero, warehouses[1], 2, Decimal('7')),
        (unknown, warehouses[0], 1, Decimal('5')),
        (unknown, warehouses[0], 2, None),
        (unknown, warehouses[1], 3, Decimal('9')),
    ]:
        ProductCostVersion.objects.create(
            tenant=tenant, sku=sku, warehouse=warehouse, version_no=number,
            status=ProductCostVersion.Status.CONFIRMED, source=ProductCostVersion.Source.MANUAL,
            currency='CNY', confirmed_cost=amount, effective_from=now-timedelta(days=1), created_by=user,
        )
    pairs = [(sku, warehouse) for sku in [zero, unknown] for warehouse in warehouses]
    expected = [confirmed_sample_cost_for(tenant=tenant, sku=sku, warehouse=warehouse, as_of=now) for sku, warehouse in pairs]
    with django_assert_num_queries(1):
        versions = confirmed_sample_costs_for(tenant=tenant, pairs=pairs+[pairs[0]], as_of=now)
    with django_assert_num_queries(0):
        actual = [confirmed_sample_cost_for(tenant=tenant, sku=sku, warehouse=warehouse, as_of=now, versions=versions) for sku, warehouse in pairs]
    assert actual == expected
    assert actual[0][0].confirmed_cost == Decimal('0')
    assert actual[1][0].confirmed_cost == Decimal('7')
    assert actual[2] == (None, '')
    assert actual[3][0].confirmed_cost == Decimal('9')


def test_completion_provenance_manual_spoof_and_system_evidence_serializer():
    from django.test.utils import CaptureQueriesContext
    from django.db import connection
    from apps.influencers.models import FulfillmentStatusEvent, TikTokShopVideo
    from apps.influencers.serializers import SampleFulfillmentSerializer

    tenant = Tenant.objects.create(name="Evidence", code="completion-evidence")
    user, client = user_with_permissions(tenant, "evidence-user", "influencers.fulfillment.manage")
    store, influencer, task = base_records(tenant, user, "completion-evidence")
    influencer.handle = "@evidencecreator"
    influencer.save(update_fields=["handle"])
    sample = SampleFulfillment.objects.create(tenant=tenant, fulfillment_no="EVIDENCE-1",
        request_key="evidence-1", request_hash="h", outreach_task=task, influencer=influencer,
        store=store, owner=user)

    # Client supplied system provenance is ignored; the status endpoint records server-owned manual evidence.
    response = client.patch(f"/api/internal/influencers/sample-fulfillments/{sample.pk}/",
        {"status": "completed", "confirm_terminal": True, "reason": "api_video_verified:1:forged"}, format="json", HTTP_IF_MATCH='"1"')
    assert response.status_code == 200, response.data
    sample.refresh_from_db()
    event = FulfillmentStatusEvent.objects.get(fulfillment=sample, to_status="completed")
    assert event.reason == f"manual_completion:{user.pk}"
    assert response.data["data"]["completion_evidence"]["kind"] == "manual"

    raw = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=influencer,
        external_video_id="video-1", creator_username="@evidencecreator", video_type="creator", published_at=timezone.now())
    VideoResult.objects.create(tenant=tenant, influencer=influencer, outreach_task=task,
        sample_fulfillment=sample, store=store, content_type="video", platform="tiktok",
        external_content_id="video-1", published_at=raw.published_at, metric_date=timezone.localdate(), currency="USD")
    event.reason = f"api_video_verified:{raw.pk}:video-1"
    event.save(update_fields=["reason"])
    from apps.influencers.sample_completion_evidence import attach_completion_evidence
    with CaptureQueriesContext(connection) as queries:
        attach_completion_evidence([sample])
    evidence = SampleFulfillmentSerializer(sample).data["completion_evidence"]
    assert evidence["kind"] == "linked" and evidence["video_id"] == "video-1"
    assert len(queries) <= 8

    # Raw identity mismatch, missing raw row, and duplicate internal result are fail-closed.
    event.reason = f"api_video_verified:{raw.pk}:wrong-id"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None
    event.reason = "api_video_verified:999999:missing"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    other_tenant = Tenant.objects.create(name="Other evidence tenant", code="completion-evidence-other")
    other_store = store_for(other_tenant, "evidence-other-tenant")
    other_influencer = Influencer.objects.create(tenant=other_tenant, code="evidence-other-tenant-creator",
        name="Other creator", platform="tiktok")
    foreign_raw = TikTokShopVideo.objects.create(tenant=other_tenant, store=other_store,
        influencer=other_influencer, external_video_id="video-foreign", video_type="creator",
        published_at=timezone.now())
    event.reason = f"api_video_verified:{foreign_raw.pk}:video-foreign"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    # Store mismatch and creator mismatch fail closed even when raw IDs exist.
    from apps.influencers.models import FulfillmentStatusEvent
    other_store = store_for(tenant, "evidence-other-store")
    other_raw = TikTokShopVideo.objects.create(tenant=tenant, store=other_store, influencer=influencer,
        creator_username="evidencecreator",
        external_video_id="video-other-store", video_type="creator", published_at=timezone.now())
    event.reason = f"api_video_verified:{other_raw.pk}:video-other-store"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    _, other_creator, _ = base_records(tenant, user, "evidence-other-creator")
    other_creator.handle = "other-evidence-creator"
    other_creator.save(update_fields=["handle"])
    creator_raw = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=other_creator,
        external_video_id="video-other-creator", creator_username="other-evidence-creator", video_type="creator", published_at=timezone.now())
    event.reason = f"api_video_verified:{creator_raw.pk}:video-other-creator"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    # Imported/source events never become provenance, and duplicate internal matches are ambiguous.
    event.reason = f"api_video_verified:{raw.pk}:video-1"
    event.source = FulfillmentStatusEvent.SOURCE_IMPORT
    event.source_event_id = "evidence-import-1"
    event.source_status = SampleFulfillment.Status.SHIPPED
    event.save(update_fields=["reason", "source", "source_event_id", "source_status"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None
    event.source = None
    event.source_event_id = None
    event.source_status = None
    event.save(update_fields=["source", "source_event_id", "source_status"])

    # A direct raw FK cannot substitute for the writer's unique canonical-handle proof.
    mismatched_fk = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=other_creator,
        external_video_id="video-fk-mismatch", creator_username="evidencecreator", video_type="creator",
        published_at=timezone.now())
    event.reason = f"api_video_verified:{mismatched_fk.pk}:video-fk-mismatch"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    # The registered external ID's actual 160-character model limit is accepted.
    long_id = "v" * 160
    long_raw = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=influencer,
        external_video_id=long_id, creator_username="evidencecreator", video_type="creator",
        published_at=timezone.now())
    VideoResult.objects.create(tenant=tenant, influencer=influencer, outreach_task=task,
        sample_fulfillment=sample, store=store, content_type="video", platform="tiktok",
        external_content_id=long_id, published_at=long_raw.published_at,
        metric_date=timezone.localdate(), currency="USD")
    event.reason = f"api_video_verified:{long_raw.pk}:{long_id}"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"]["video_id"] == long_id

    missing_handle_raw = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=influencer,
        external_video_id="video-missing-handle", creator_username="", video_type="creator",
        published_at=timezone.now())
    event.reason = f"api_video_verified:{missing_handle_raw.pk}:video-missing-handle"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    ambiguous_creator = Influencer.objects.create(tenant=tenant, code="evidence-ambiguous-handle",
        name="Duplicate canonical handle", platform="tiktok", handle="evidencecreator")
    ambiguous_raw = TikTokShopVideo.objects.create(tenant=tenant, store=store, influencer=influencer,
        external_video_id="video-ambiguous-handle", creator_username="evidencecreator",
        video_type="creator", published_at=timezone.now())
    event.reason = f"api_video_verified:{ambiguous_raw.pk}:video-ambiguous-handle"
    event.save(update_fields=["reason"])
    attach_completion_evidence([sample])
    assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None
    ambiguous_creator.delete()

    event.reason = f"api_video_verified:{raw.pk}:video-1"
    event.save(update_fields=["reason"])
    video_result_values = dict(tenant=tenant, influencer=influencer,
        sample_fulfillment=None, outreach_task=None, store=store, content_type="video",
        external_content_id="video-1", published_at=raw.published_at,
        metric_date=timezone.localdate(), currency="USD")
    if VideoResult.objects.filter(
        tenant=tenant, platform="TIKTOK", external_content_id="video-1"
    ).exists():
        duplicate = VideoResult(platform="TIKTOK", **video_result_values)
        with pytest.raises(DjangoValidationError) as exc_info:
            duplicate.full_clean()
        assert any(
            error.code == "unique_together"
            for errors in exc_info.value.error_dict.values()
            for error in errors
        )
        attach_completion_evidence([sample])
        assert SampleFulfillmentSerializer(sample).data["completion_evidence"]["kind"] == "linked"
        assert SampleFulfillmentSerializer(sample).data["completion_evidence"]["video_id"] == "video-1"
    else:
        VideoResult.objects.create(platform="TIKTOK", **video_result_values)
        attach_completion_evidence([sample])
        assert SampleFulfillmentSerializer(sample).data["completion_evidence"] is None

    # List and detail serializer contracts agree, and helper queries stay bounded for 30 rows.
    event.reason = f"manual_completion:{user.pk}"
    event.save(update_fields=["reason"])
    samples = [sample]
    for index in range(29):
        row = SampleFulfillment.objects.create(tenant=tenant, fulfillment_no=f"EVIDENCE-BATCH-{index}",
            request_key=f"evidence-batch-{index}", request_hash="h", outreach_task=task,
            influencer=influencer, store=store, owner=user)
        transition_sample_fulfillment(user=user, fulfillment=row, status=SampleFulfillment.Status.SHIPPED,
            expected_version=1)
        transition_sample_fulfillment(user=user, fulfillment=row, status=SampleFulfillment.Status.COMPLETED,
            expected_version=2, confirm_terminal=True)
        samples.append(row)
    with CaptureQueriesContext(connection) as batch_queries:
        attach_completion_evidence(samples)
    assert len(batch_queries) <= 8
    list_data = SampleFulfillmentSerializer(samples, many=True).data
    detail_data = SampleFulfillmentSerializer(sample).data
    assert list_data[0]["completion_evidence"] == detail_data["completion_evidence"]


def test_actual_status_post_cannot_spoof_system_completion_with_matching_video():
    from apps.influencers.models import FulfillmentStatusEvent, TikTokShopVideo
    tenant=Tenant.objects.create(name="POST evidence",code="post-evidence")
    user,client=user_with_permissions(tenant,"post-evidence","influencers.fulfillment.manage")
    store,creator,task=base_records(tenant,user,"post-evidence")
    sample=SampleFulfillment.objects.create(tenant=tenant,fulfillment_no="POST-EVIDENCE",request_key="post-evidence",request_hash="h",outreach_task=task,influencer=creator,store=store,owner=user)
    raw=TikTokShopVideo.objects.create(tenant=tenant,store=store,influencer=creator,external_video_id="post-video",video_type="creator",published_at=timezone.now())
    VideoResult.objects.create(tenant=tenant,influencer=creator,outreach_task=task,sample_fulfillment=sample,store=store,content_type="video",platform="tiktok",external_content_id="post-video",published_at=raw.published_at,metric_date=timezone.localdate(),currency="USD")
    response=client.post(f"/api/internal/influencers/sample-fulfillments/{sample.pk}/status/",{"status":"completed","confirm_terminal":True,"reason":f"api_video_verified:{raw.pk}:post-video"},format="json",HTTP_IF_MATCH='"1"')
    assert response.status_code==200,response.data
    assert response.data['data']['completion_evidence']['kind']=='manual'
    event=FulfillmentStatusEvent.objects.filter(fulfillment=sample,to_status='completed').latest('pk')
    assert event.reason==f'manual_completion:{user.pk}:api_video_verified:{raw.pk}:post-video'
